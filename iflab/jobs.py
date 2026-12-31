"""Background jobs with steps, progress and a live log (polled by the GUI)."""
import os
import re
import subprocess
import threading
import time
import uuid
from collections import deque

from .tools import which


ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]|\[[0-9;]*m")


# Rough share of the total time per step, for one honest overall percentage
WEIGHT = {"Full backup": 60, "Decrypt backup": 10, "Hash evidence (SHA-256)": 3, "Hash working copy": 3, "Analyze artifacts": 12, "Hash results": 1,
          "Spyware scan (mvt)": 3, "Sysdiagnose (press buttons on phone)": 60, "Verify evidence": 10}


class Cancelled(Exception):
    pass


class Job:
    def __init__(self, title: str, case_id: str, steps: list[str]):
        self.id = uuid.uuid4().hex[:12]
        self.title = title
        self.case_id = case_id
        self.steps = [{"name": s, "status": "pending", "detail": "", "progress": 0.0, "seconds": None} for s in steps]
        self.state = "queued"
        self.error = ""
        self.started = time.time()
        self.ended = None
        self.log_lines: deque[str] = deque(maxlen=3000)
        self._secrets: list[str] = []
        self.result_ready = False    # results can be opened although later steps are still running
        self._procs: set[subprocess.Popen] = set()
        self._here = threading.local()      # the step this thread is working on (steps can run side by side)
        self._cancel = threading.Event()

    # ---- secrets never reach the log ----
    def add_secret(self, s: str):
        if s:
            self._secrets.append(s)

    def log(self, msg: str):
        msg = ANSI.sub("", str(msg))
        for s in self._secrets:
            msg = msg.replace(s, "********")
        for line in str(msg).splitlines() or [""]:
            self.log_lines.append(time.strftime("%H:%M:%S ") + line)

    # ---- steps ----
    def _find(self, name):
        return next(s for s in self.steps if s["name"] == name)

    @property
    def progress(self) -> float:
        """Progress (0-100) of the step the calling thread works on, else of the first running step."""
        st = getattr(self._here, "step", None) or next((s for s in self.steps if s["status"] == "running"), None)
        return st["progress"] if st else 0.0

    @progress.setter
    def progress(self, v: float):
        st = getattr(self._here, "step", None)
        if st:
            st["progress"] = round(float(v), 1)

    def begin(self, name: str):
        self.check_cancel()
        st = self._find(name)
        self._here.step = st
        st["status"], st["started"] = "running", time.time()
        self.progress = 0
        self.log(f"== {name} ==")

    def note(self, detail: str):
        """What the current step is doing right now (shown next to it while it runs)."""
        st = getattr(self._here, "step", None)
        if st:
            st["detail"] = detail

    def finish(self, name: str, detail: str = "", status: str = "done"):
        st = self._find(name)
        st["status"], st["detail"], st["progress"] = status, detail, 100.0
        if st.get("started"):
            st["seconds"] = round(time.time() - st["started"], 1)
        if detail:
            self.log(f"   {name}: {detail}")

    def skip(self, name: str, why: str):
        self.finish(name, why, "skipped")

    def check_cancel(self):
        if self._cancel.is_set():
            raise Cancelled()

    def cancel(self):
        self._cancel.set()
        for p in list(self._procs):
            if p.poll() is None:
                p.terminate()

    def together(self, *branches):
        """Run several functions side by side and wait for all. The first real error is raised once all ended;
        a failing branch stops the others (their external commands are terminated)."""
        errors: list[BaseException] = []

        def go(fn):
            try:
                fn()
            except BaseException as e:      # noqa: BLE001 - handed to the caller below
                errors.append(e)
                self.cancel()
        threads = [threading.Thread(target=go, args=(fn,), daemon=True) for fn in branches]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        if errors:
            raise next((e for e in errors if not isinstance(e, Cancelled)), errors[0])

    # ---- run an external command, streaming output ----
    def run(self, args: list[str], env: dict | None = None, progress_re: str | None = None,
            cwd: str | None = None) -> tuple[int, str]:
        exe = which(args[0])
        if not exe:
            raise RuntimeError(f"{args[0]} is not installed")
        full_env = dict(os.environ)
        full_env.update(env or {})
        # plain, unwrapped output from tools that use colour/rich formatting
        full_env.update({"PYTHONUNBUFFERED": "1", "NO_COLOR": "1", "TERM": "dumb", "COLUMNS": "250"})
        self.log("$ " + " ".join([os.path.basename(exe)] + args[1:]))
        proc = subprocess.Popen([exe] + args[1:], stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                env=full_env, cwd=cwd, stdin=subprocess.DEVNULL)
        self._procs.add(proc)
        tail: deque[str] = deque(maxlen=200)
        buf = b""
        pat = re.compile(progress_re) if progress_re else None
        last_logged = ""
        prev_line = ""
        while True:
            chunk = proc.stdout.read1(65536)
            if not chunk:
                break
            buf += chunk
            parts = re.split(rb"[\r\n]", buf)
            buf = parts.pop()
            for raw in parts:
                line = raw.decode(errors="replace").rstrip()
                if not line or line == prev_line:   # drop blank and repeated lines
                    continue
                prev_line = line
                tail.append(line)
                if pat:
                    m = pat.search(line)
                    if m:
                        self.progress = min(100.0, float(m.group(1)))
                        # progress bars print constantly; only log every 5%
                        key = f"{int(self.progress)//5}"
                        if key == last_logged:
                            continue
                        last_logged = key
                self.log(line)
            if self._cancel.is_set():
                proc.terminate()
        rc = proc.wait()
        self._procs.discard(proc)
        if self._cancel.is_set():
            raise Cancelled()
        return rc, "\n".join(tail)

    @property
    def overall(self) -> float:
        steps = [s for s in self.steps if s["status"] != "skipped"]
        total = sum(WEIGHT.get(s["name"], 1) for s in steps) or 1
        done = sum(WEIGHT.get(s["name"], 1) * (100 if s["status"] == "done" else
                                               s["progress"] if s["status"] == "running" else 0) for s in steps)
        return round(min(100.0, done / total), 1)

    def to_dict(self) -> dict:
        return {"id": self.id, "title": self.title, "case_id": self.case_id, "state": self.state,
                "steps": [{k: v for k, v in st.items() if k != "started"} | (
                    {"seconds": round(time.time() - st["started"], 1)} if st["status"] == "running" else {})
                    for st in self.steps], "result_ready": self.result_ready, "overall": self.overall,
                "progress": round(self.progress, 1), "error": self.error,
                "started": self.started, "ended": self.ended,
                "elapsed": round((self.ended or time.time()) - self.started),
                "log": list(self.log_lines)[-400:]}


class JobBusy(RuntimeError):
    """Raised when a job can't start because its case is busy."""


class JobManager:
    def __init__(self):
        self.jobs: dict[str, Job] = {}
        self._lock = threading.Lock()

    def busy(self, case_id: str) -> bool:
        """A job is queued/running for this case, or it is being deleted."""
        from .cases import is_deleting
        return is_deleting(case_id) or any(j.case_id == case_id for j in self.running())

    def start(self, job: Job, fn) -> Job:
        """Start a job. Refuses (JobBusy) when another job is queued/running for the same case or the case is
        being deleted: two jobs on one case would race on case.db, keychain.db and the decrypted copy."""
        from .cases import is_deleting

        def runner():
            job.state = "running"
            try:
                fn(job)
                job.state = "done"
            except Cancelled:
                job.state = "cancelled"
                job.log("Cancelled by user.")
            except Exception as e:  # report every failure in the GUI
                job.state = "failed"
                job.error = str(e)
                job.log(f"ERROR: {e}")
                for st in job.steps:
                    if st["status"] == "running":
                        st["status"] = "failed"
            finally:
                job.ended = time.time()
        with self._lock:
            if job.case_id and (is_deleting(job.case_id) or any(
                    j.case_id == job.case_id and j.state in ("queued", "running") for j in self.jobs.values())):
                raise JobBusy("Another job is already running for this case (or it is being deleted). "
                              "Wait for it to finish or cancel it first.")
            self.jobs[job.id] = job
        threading.Thread(target=runner, daemon=True, name=f"job-{job.id}").start()
        return job

    def get(self, job_id: str) -> Job | None:
        return self.jobs.get(job_id)

    def for_case(self, case_id: str) -> list[Job]:
        return sorted((j for j in self.jobs.values() if j.case_id == case_id), key=lambda j: -j.started)

    def stop_all(self):
        """The app is closing: end the external commands of running jobs."""
        for j in self.running():
            j.cancel()

    def running(self) -> list[Job]:
        return [j for j in self.jobs.values() if j.state in ("queued", "running")]


MANAGER = JobManager()
