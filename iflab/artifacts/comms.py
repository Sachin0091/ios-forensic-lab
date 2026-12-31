"""Calls, messages, app interactions, contacts, calendar, reminders and notes."""
from ..analysis.personal import note_text
from . import decode
from .engine import artifact, sql

COM, CON = "Communication", "Contacts & calendar"
CALLS = "HomeDomain/Library/CallHistoryDB/CallHistory.storedata"
SMS = "HomeDomain/Library/SMS/sms.db"
DUET = "HomeDomain/Library/CoreDuet/People/interactionC.db"
CAL = "HomeDomain/Library/Calendar/Calendar.sqlitedb"
NOTES = "*/NoteStore.sqlite"
REM = "*/Container_v1/Stores/*.sqlite"

sql("calls", COM, "Call history", "Phone, FaceTime and app calls, with everyone who took part.", [CALLS, "HomeDomain/Library/CallHistoryDB/CallHistoryTemp.storedata", "*/call_history.db"],
    ["""select c.ZDATE, case when c.ZDURATION > 0 then c.ZDATE + c.ZDURATION end, case c.ZORIGINATED when 1 then 'Outgoing' else 'Incoming' end,
       case when c.ZANSWERED = 1 or c.ZDURATION > 0 then 'Answered' when c.ZORIGINATED = 1 then 'Not answered' else 'Missed' end,
       case c.ZCALLTYPE when 1 then 'Phone' when 8 then 'FaceTime video' when 16 then 'FaceTime audio' else coalesce(c.ZSERVICE_PROVIDER, 'App call') end,
       c.ZADDRESS, c.ZNAME, round(c.ZDURATION), c.ZLOCATION, upper(c.ZISO_COUNTRY_CODE), c.ZSERVICE_PROVIDER,
       (select group_concat(h.ZVALUE, ', ') from Z_2REMOTEPARTICIPANTHANDLES j join ZHANDLE h on h.Z_PK = j.Z_4REMOTEPARTICIPANTHANDLES
        where j.Z_2REMOTEPARTICIPANTCALLS = c.Z_PK), c.ZDISCONNECTED_CAUSE, c.ZREAD, c.ZBLOCKEDBYEXTENSIONNAME, c.ZWASEMERGENCYCALL
       from ZCALLRECORD c order by c.ZDATE desc""",
     """select date - 978307200, case when duration > 0 then date - 978307200 + duration end, case when flags & 1 then 'Outgoing' else 'Incoming' end,
        case when duration > 0 then 'Answered' when flags & 1 then 'Not answered' else 'Missed' end, case when flags & 16 then 'FaceTime' else 'Phone' end,
        address, null, duration, null, upper(country_code), null, null, null, read, null, null from call order by date desc"""],
    [("Start", "t:apple"), ("End", "t:apple"), "Direction", "Result", "Type", "Number / address", "Name", "Seconds", "Place of number", "Country",
     "Service", "Participants", "Disconnect code", ("Seen", "yes"), "Blocked by", ("Emergency call", "yes")])


@artifact("messages", COM, "Messages", "SMS, iMessage and RCS with read, delivery, edit and unsend times.",
          [("Sent", "t:apple"), ("Read", "t:apple"), ("Delivered", "t:apple"), "Direction", "Contact", "Chat", "Service", "Text", "Attachments",
           ("Edited", "t:apple"), ("Unsent", "t:apple"), "Subject", "Reaction / effect", ("Reply", "yes"), ("Recently deleted", "t:apple"), "Row"])
def messages(src):
    for f in src.files(SMS):
        for r in src.query(f, """select m.date, m.date_read, m.date_delivered, m.is_from_me, h.id, coalesce(nullif(c.display_name, ''),
                c.chat_identifier), m.service, m.text, m.attributedBody, (select group_concat(coalesce(a.transfer_name, a.filename), ', ')
                from message_attachment_join j join attachment a on a.ROWID = j.attachment_id where j.message_id = m.ROWID),
                m.date_edited, m.date_retracted, m.subject, m.associated_message_type, m.expressive_send_style_id, m.associated_message_emoji,
                m.reply_to_guid is not null and m.thread_originator_guid is not null, (select max(delete_date) from chat_recoverable_message_join
                where message_id = m.ROWID), m.ROWID from message m left join handle h on h.ROWID = m.handle_id
                left join chat_message_join cm on cm.message_id = m.ROWID left join chat c on c.ROWID = cm.chat_id order by m.date desc"""):
            kind = {2000: "Loved", 2001: "Liked", 2002: "Disliked", 2003: "Laughed", 2004: "Emphasized", 2005: "Questioned",
                    2006: f"Reacted {r[15] or ''}", 1000: "Sticker"}.get(r[13], "") or (r[14] or "").rsplit(".", 1)[-1]
            yield (*r[:3], "Sent" if r[3] else "Received", r[4], r[5], r[6], r[7] or decode.attributed(r[8]), r[9], r[10], r[11], r[12],
                   kind, r[16], r[17], r[18])


sql("message_attachments", COM, "Message attachments", "Files sent and received in Messages.", SMS,
    """select a.created_date, case a.is_outgoing when 1 then 'Sent' else 'Received' end, h.id, coalesce(a.transfer_name, a.filename), a.mime_type,
       a.total_bytes, a.filename, case a.is_sticker when 1 then 'Sticker' else '' end from attachment a
       left join message_attachment_join j on j.attachment_id = a.ROWID left join message m on m.ROWID = j.message_id
       left join handle h on h.ROWID = m.handle_id order by a.created_date desc""",
    [("Created", "t:apple"), "Direction", "Contact", "File name", "Type", "Bytes", "Path on phone", "Kind"])


@artifact("message_gaps", COM, "Missing messages", "Gaps in the numbering of the message table: rows that were deleted. The times are those of the messages around each gap.",
          [("Message before", "t:apple"), ("Message after", "t:apple"), "First missing row", "Last missing row", "Missing"], timeline="Messages deleted")
def gaps(src):
    for f in src.files(SMS):
        prev = None
        top = next(src.query(f, "select seq from sqlite_sequence where name = 'message'"), (0,))[0]
        for rid, d in src.query(f, "select ROWID, date from message order by ROWID"):
            if prev and rid - prev[0] > 1:
                yield prev[1], d, prev[0] + 1, rid - 1, rid - prev[0] - 1
            prev = rid, d
        if prev and top and top > prev[0]:
            yield prev[1], None, prev[0] + 1, top, top - prev[0]


sql("chats", COM, "Conversations", "Every Messages conversation, including empty ones left after deletion.", SMS,
    """select max(m.date), min(m.date), coalesce(nullif(c.display_name, ''), c.chat_identifier), case c.style when 43 then 'Group' else 'Single' end,
       c.service_name, count(m.ROWID), sum(m.is_from_me), (select group_concat(h.id, ', ') from chat_handle_join j join handle h on h.ROWID = j.handle_id
       where j.chat_id = c.ROWID), c.is_archived, c.is_filtered from chat c left join chat_message_join cm on cm.chat_id = c.ROWID
       left join message m on m.ROWID = cm.message_id group by c.ROWID order by 1 desc""",
    [("Last message", "t:apple"), ("First message", "t:apple"), "Conversation", "Kind", "Service", "Messages kept", "Sent", "Members", ("Archived", "yes"),
     "Filter"])


@artifact("message_links", COM, "Links in messages", "Web links shared in Messages, with the saved preview.",
          [("Sent", "t:apple"), "Direction", "Contact", "URL", "Title", "Summary", "Site"])
def links(src):
    for f in src.files(SMS):
        for d, me, h, blob in src.query(f, """select m.date, m.is_from_me, h.id, m.payload_data from message m left join handle h
                on h.ROWID = m.handle_id where m.balloon_bundle_id = 'com.apple.messages.URLBalloonProvider' and m.payload_data is not null"""):
            meta = (decode.plist(blob) or {}).get("richLinkMetadata") or {}
            url = meta.get("URL") or meta.get("originalURL") or ""
            yield d, "Sent" if me else "Received", h, url, meta.get("title"), meta.get("summary"), meta.get("siteName")


@artifact("message_drafts", COM, "Unsent drafts", "Text typed in Messages but not sent.", [("Changed", "t:unix"), "Chat", "Text"])
def drafts(src):
    for f in src.files("HomeDomain/Library/SMS/Drafts/*/composition.plist"):
        d = src.plist(f) or {}
        t = d.get("text")
        yield f.mtime, f.path.split("/")[-2], decode.attributed(t) if isinstance(t, bytes) and decode.plist(t) is None else decode.simplify(t)


@artifact("message_settings", "Accounts & settings", "Message retention", "How long the phone keeps messages.", ["Setting", "Value"])
def retention(src):
    for f in src.files("HomeDomain/Library/Preferences/com.apple.MobileSMS.plist"):
        d = src.plist(f) or {}
        days = d.get("KeepMessageForDays")
        if "KeepMessageForDays" in d or "SSKeepMessages" in d:
            yield "Keep messages", {0: "Forever", 30: "30 days", 365: "1 year"}.get(days, "Forever" if days is None else f"{days} days")
        for k in ("KeepMessagesVersionID", "DeleteVerificationCodes", "MMSShowCharacterCount"):
            if k in d:
                yield k, d[k]


sql("interactions", COM, "App interactions", "Messages, calls and shares that iOS logged for its suggestions, from any app.", DUET,
    """select i.ZSTARTDATE, i.ZENDDATE, i.ZBUNDLEID, case i.ZDIRECTION when 0 then 'Incoming' when 1 then 'Outgoing' else i.ZDIRECTION end,
       s.ZDISPLAYNAME, s.ZIDENTIFIER, (select group_concat(coalesce(r.ZDISPLAYNAME, r.ZIDENTIFIER), ', ') from Z_2INTERACTIONRECIPIENT j
       join ZCONTACTS r on r.Z_PK = j.Z_2RECIPIENTS where j.Z_3INTERACTIONRECIPIENT = i.Z_PK), i.ZGROUPNAME, i.ZRECIPIENTCOUNT, i.ZISRESPONSE,
       i.ZTARGETBUNDLEID, i.ZDOMAINIDENTIFIER, i.ZDERIVEDINTENTIDENTIFIER from ZINTERACTIONS i left join ZCONTACTS s on s.Z_PK = i.ZSENDER
       order by i.ZSTARTDATE desc""",
    [("Start", "t:apple"), ("End", "t:apple"), "App", "Direction", "Sender", "Sender address", "Recipients", "Group", "Recipient count",
     ("Reply", "yes"), "Shared to app", "Conversation id", "Intent"])
sql("interaction_people", CON, "People iOS learned", "Contacts from app interactions, with first and last contact dates and counts.", DUET,
    """select max(coalesce(ZLASTINCOMINGSENDERDATE, 0), coalesce(ZLASTOUTGOINGRECIPIENTDATE, 0), coalesce(ZLASTINCOMINGRECIPIENTDATE, 0)), ZCREATIONDATE,
       ZDISPLAYNAME, ZIDENTIFIER, ZINCOMINGSENDERCOUNT, ZOUTGOINGRECIPIENTCOUNT, ZINCOMINGRECIPIENTCOUNT from ZCONTACTS order by 1 desc""",
    [("Last contact", "t:apple"), ("First seen", "t:apple"), "Name", "Address", "Received from", "Sent to", "Groups received"])
sql("interaction_files", COM, "Shared content", "Photos, links and text shared between apps.", DUET,
    """select coalesce(a.ZCREATIONDATE, i.ZSTARTDATE), i.ZBUNDLEID, i.ZTARGETBUNDLEID, a.ZUTI, a.ZCONTENTTEXT, a.ZCONTENTURL, a.ZCONTENTTITLE, a.ZSIZEINBYTES, a.ZPHOTOLOCALIDENTIFIER
       from ZATTACHMENT a left join Z_1INTERACTIONS j on j.Z_1ATTACHMENTS = a.Z_PK left join ZINTERACTIONS i on i.Z_PK = j.Z_3INTERACTIONS order by 1 desc""",
    [("Shared", "t:apple"), "From app", "To app", "Type", "Text", "URL", "Title", "Bytes", "Photo id"])


@artifact("recents", CON, "Recent addresses", "Addresses used recently in Mail, Messages, Maps and other apps, including people who aren't contacts.",
          [("Last used", "t:auto"), "Address", "Name", "Kind", "Your address", "App", "Times used", "All dates"])
def recents(src):
    for f in src.files("HomeDomain/Library/Recents/Recents"):
        for r in src.query(f, """select r.last_date, c.address, coalesce(c.display_name, r.display_name), c.kind, r.sending_address, r.bundle_identifier,
                r.count, r.dates from recents r left join contacts c on c.recent_id = r.ROWID order by r.last_date desc"""):
            dates = r[7].decode("utf-8", "replace") if isinstance(r[7], bytes) else str(r[7] or "")
            yield (*r[:5], src.app(r[5]), r[6], ", ".join(src.local(float(x)) for x in dates.split(",") if x.strip().replace(".", "", 1).isdigit()))


@artifact("contacts", CON, "Contacts", "The full address book.",
          [("Created", "t:apple"), ("Changed", "t:apple"), "Name", "Organization", "Phones", "Emails", "Addresses / links", "Birthday", "Nickname",
           "Job", "Note", "Account"])
def contacts(src):
    for f in src.files("HomeDomain/Library/AddressBook/AddressBook.sqlitedb"):
        vals = {}
        sub = {}
        for pid, v in src.query(f, "select parent_id, group_concat(value, ', ') from ABMultiValueEntry group by parent_id"):
            sub[pid] = v
        for uid, rid, prop, v in src.query(f, "select UID, record_id, property, value from ABMultiValue"):
            vals.setdefault(rid, {}).setdefault({3: "p", 4: "e"}.get(prop, "o"), []).append(str(v if v is not None else sub.get(uid, "")))
        stores = dict(src.query(f, "select ROWID, Name from ABStore"))
        for r in src.query(f, """select ROWID, CreationDate, ModificationDate, First, Middle, Last, Organization, Birthday, Nickname, JobTitle, Note, StoreID
                                 from ABPerson"""):
            v = vals.get(r[0], {})
            b = src.local(float(r[7]), "apple")[:10] if str(r[7] or "").replace(".", "", 1).lstrip("-").isdigit() else r[7]
            yield (r[1], r[2], " ".join(x for x in r[3:6] if x), r[6], ", ".join(v.get("p", [])), ", ".join(v.get("e", [])),
                   ", ".join(x for x in v.get("o", []) if x), b, r[8], r[9], r[10], stores.get(r[11], ""))


sql("voicemail", COM, "Voicemail", "Visual voicemail records, including deleted ones.", "HomeDomain/Library/Voicemail/voicemail.db",
    "select date, sender, callback_num, duration, case when trashed_date > 0 then 'yes' else '' end from voicemail order by date desc",
    [("Received", "t:unix"), "From", "Callback number", "Seconds", "Deleted"])

sql("calendar_events", CON, "Calendar events", "Events from every calendar, with invitations and alerts.", CAL,
    """select i.start_date, i.end_date, i.summary, c.title, s.name, l.title, i.description, i.url, i.conference_url, i.all_day,
       (select group_concat(coalesce(d.display_name, p.email), ', ') from Participant p left join Identity d on d.ROWID = p.identity_id where p.owner_id = i.ROWID),
       i.creation_date, i.last_modified from CalendarItem i left join Calendar c on c.ROWID = i.calendar_id left join Store s on s.ROWID = c.store_id
       left join Location l on l.ROWID = i.location_id order by i.start_date desc""",
    [("Start", "t:apple"), ("End", "t:apple"), "Event", "Calendar", "Account", "Place", "Notes", "URL", "Meeting link", ("All day", "yes"), "People",
     ("Created", "t:apple"), ("Changed", "t:apple")])
sql("calendars", CON, "Calendars", "Calendars and the accounts they belong to.", CAL,
    """select c.title, s.name, c.self_identity_email, c.owner_identity_email, c.shared_owner_name, c.shared_owner_address, c.sharing_status,
       (select count(*) from CalendarItem i where i.calendar_id = c.ROWID) from Calendar c left join Store s on s.ROWID = c.store_id""",
    ["Calendar", "Account", "Your email", "Owner email", "Shared by", "Shared by address", "Sharing", "Events"])
sql("reminders", CON, "Reminders", "Reminders, open and completed.", REM,
    """select r.ZCREATIONDATE, r.ZDUEDATE, r.ZCOMPLETIONDATE, r.ZTITLE, r.ZNOTES, l.ZNAME, r.ZCOMPLETED, r.ZFLAGGED, r.ZMARKEDFORDELETION, r.ZLASTMODIFIEDDATE
       from ZREMCDREMINDER r left join ZREMCDBASELIST l on l.Z_PK = r.ZLIST order by 1 desc""",
    [("Created", "t:apple"), ("Due", "t:apple"), ("Completed on", "t:apple"), "Title", "Notes", "List", ("Completed", "yes"), ("Flagged", "yes"),
     ("Deleted", "yes"), ("Changed", "t:apple")])


def _coalesce(src, f, table, stem, alias):
    """The Notes database spreads one attribute over numbered columns (ZTITLE, ZTITLE1, ...)."""
    import re
    cols = [r[1] for r in src.query(f, f"select * from pragma_table_info('{table}')")]
    hit = [f"{alias}.{c}" for c in cols if re.fullmatch(stem + r"\d*", c)]
    return f"coalesce({', '.join(hit)}, null)" if hit else "NULL"


sql("notes_old", CON, "Notes (before iOS 9)", "Notes kept in the older Notes database.", "HomeDomain/Library/Notes/notes.sqlite",
    """select n.ZCREATIONDATE, n.ZMODIFICATIONDATE, n.ZTITLE, b.ZCONTENT, n.ZAUTHOR from ZNOTE n left join ZNOTEBODY b on b.ZOWNER = n.Z_PK order by 2 desc""",
    [("Created", "t:apple"), ("Changed", "t:apple"), "Title", "Text (HTML)", "Author"])


@artifact("notes", CON, "Notes", "Apple Notes with their full text. Locked notes show only their title.",
          [("Created", "t:apple"), ("Changed", "t:apple"), "Title", "Text", "Folder", "Account", ("Locked", "yes"), "Password hint", ("Deleted", "yes"),
           ("Pinned", "yes"), "Attachments"])
def notes(src):
    for f in src.files(NOTES):
        def c(stem, a="o"):
            return _coalesce(src, f, "ZICCLOUDSYNCINGOBJECT", stem, a)
        for r in src.query(f, f"""select {c('ZCREATIONDATE')}, {c('ZMODIFICATIONDATE')}, {c('ZTITLE')}, d.ZDATA, {c('ZSNIPPET')}, {c('ZTITLE', 'f')},
                {c('ZNAME', 'a')}, {c('ZISPASSWORDPROTECTED')}, {c('ZPASSWORDHINT')}, {c('ZMARKEDFORDELETION')}, {c('ZISPINNED')},
                (select count(*) from ZICCLOUDSYNCINGOBJECT x where x.ZNOTE = o.Z_PK) from ZICCLOUDSYNCINGOBJECT o
                join ZICNOTEDATA d on d.ZNOTE = o.Z_PK left join ZICCLOUDSYNCINGOBJECT f on f.Z_PK = o.ZFOLDER
                left join ZICCLOUDSYNCINGOBJECT a on a.Z_PK = {c('ZACCOUNT')} order by 2 desc"""):
            yield (r[0], r[1], r[2], "" if r[7] else note_text(r[3] or b"") or r[4], r[5], r[6], r[7], r[8],
                   r[9] or (r[5] or "").lower() == "recently deleted", r[10], r[11])


@artifact("note_attachments", CON, "Note attachments", "Photos, scans, links and drawings inside notes.",
          [("Created", "t:apple"), ("Changed", "t:apple"), "Note", "Type", "File / title", "Link", "Text found in image", "Bytes"])
def note_attachments(src):
    for f in src.files(NOTES):
        def c(stem, a="x"):
            return _coalesce(src, f, "ZICCLOUDSYNCINGOBJECT", stem, a)
        yield from src.query(f, f"""select {c('ZCREATIONDATE')}, {c('ZMODIFICATIONDATE')}, {c('ZTITLE', 'n')}, x.ZTYPEUTI, coalesce(m.ZFILENAME, x.ZTITLE, x.ZALTTEXT),
            x.ZURLSTRING, x.ZOCRSUMMARY, x.ZFILESIZE from ZICCLOUDSYNCINGOBJECT x left join ZICCLOUDSYNCINGOBJECT n on n.Z_PK = x.ZNOTE
            left join ZICCLOUDSYNCINGOBJECT m on m.Z_PK = x.ZMEDIA where x.ZTYPEUTI is not null order by 1 desc""")


@artifact("cloud_shares", "Files & cloud", "Shared notes", "Notes and folders shared through iCloud, with the people involved.",
          [("Created", "t:apple"), ("Changed", "t:apple"), "Item", "People and roles"])
def shares(src):
    for f in src.files(NOTES):
        def c(stem, a="o"):
            return _coalesce(src, f, "ZICCLOUDSYNCINGOBJECT", stem, a)
        for r in src.query(f, f"""select {c('ZCREATIONDATE')}, {c('ZMODIFICATIONDATE')}, {c('ZTITLE')}, o.ZSERVERSHAREDATA
                from ZICCLOUDSYNCINGOBJECT o where o.ZSERVERSHAREDATA is not null"""):
            d = decode.simplify(decode.plist(r[3]) or {})
            who = [v for k, v in decode.flatten(d) if k.rsplit(" > ", 1)[-1] in ("EmailAddress", "PhoneNumber", "FormattedUsername", "NS.givenName", "NS.familyName") and v]
            yield r[0], r[1], r[2], ", ".join(dict.fromkeys(map(str, who)))


sql("voice_memos", "Photos & media", "Voice memos", "Recordings made with the Voice Memos app.",
    ["*/Recordings/*Recordings.db"],
    ["""select r.ZDATE, coalesce(r.ZENCRYPTEDTITLE, r.ZCUSTOMLABEL), round(r.ZDURATION, 1), r.ZPATH, fo.ZENCRYPTEDNAME, r.ZEVICTIONDATE from ZCLOUDRECORDING r
       left join ZFOLDER fo on fo.Z_PK = r.ZFOLDER order by 1 desc""",
     "select ZDATE, ZCUSTOMLABEL, round(ZDURATION, 1), ZPATH, null, null from ZRECORDING order by 1 desc"],
    [("Recorded", "t:apple"), "Title", "Seconds", "File", "Folder", ("Deleted", "t:apple")])
