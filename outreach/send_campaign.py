"""Send the Damasol US outreach campaign from jordan.t@damasol.io (Hostinger mailbox).

Runs on YOUR computer (cloud sandboxes block SMTP). Requires Python 3.9+ and openpyxl:
    pip install openpyxl

Safe by default: without --send it only writes .eml previews you can open in any mail app.

Examples
    # 1) Preview the next 35 first-touch emails (nothing is sent)
    python send_campaign.py --workbook private/Damasol_US_Prospects.xlsx --templates templates.json --limit 35

    # 2) Send them for real (asks for the mailbox password; it is never saved)
    python send_campaign.py --workbook private/Damasol_US_Prospects.xlsx --templates templates.json --limit 35 --send

    # 3) Follow-ups (same thread): #1 four days after email 1, #2 ten days after email 1
    python send_campaign.py ... --stage followup1 --send
    python send_campaign.py ... --stage followup2 --send

The workbook's Status / Date Sent columns are updated after every successful send, and every
send is appended to private/send_log.csv (with the Message-ID used to thread follow-ups).
Rows whose Status is Replied / Interested / Meeting booked / Not interested / Unsubscribed /
Bounced are never emailed again. Add any address to private/suppression.txt to block it.
"""
import argparse
import csv
import datetime as dt
import getpass
import imaplib
import json
import os
import random
import re
import smtplib
import ssl
import sys
import time
from email.message import EmailMessage
from email.utils import formataddr, formatdate, make_msgid

from openpyxl import load_workbook

SMTP_HOST, SMTP_PORT = "smtp.hostinger.com", 465
IMAP_HOST, IMAP_PORT = "imap.hostinger.com", 993
FROM_NAME, FROM_ADDR = "Jordan T.", "jordan.t@damasol.io"
SHEETS = {"Startups": "startup", "SMEs": "sme"}
STOP_STATUSES = {"Replied", "Interested", "Meeting booked", "Not interested", "Unsubscribed", "Bounced"}
CONF_ORDER = {"High": 0, "Medium": 1, "Low": 2, "None": 3}
STAGES = {
    "first": {"needs": {"Not sent", None, ""}, "becomes": "Sent", "days_after": None, "key": "body"},
    "followup1": {"needs": {"Sent"}, "becomes": "Follow-up 1 sent", "days_after": 4, "key": "follow_up_1"},
    "followup2": {"needs": {"Follow-up 1 sent"}, "becomes": "Follow-up 2 sent", "days_after": 10, "key": "follow_up_2"},
}


def possessive(name):
    name = str(name or "").strip()
    return name + "'" if name.endswith("s") else name + "'s"


def render(text, row):
    out = (text or "").replace("{{Company}}'s", possessive(row["Company"]))
    for tag, val in (("{{FirstName}}", row["First Name"]), ("{{Company}}", row["Company"]), ("{{Hook}}", row.get("Personalization Hook") or "")):
        out = out.replace(tag, str(val or "").strip())
    return out.strip()


def read_rows(wb):
    rows = []
    for sheet, seg in SHEETS.items():
        ws = wb[sheet]
        hdr = [c.value for c in ws[1]]
        idx = {h: i for i, h in enumerate(hdr)}
        for r in range(2, ws.max_row + 1):
            vals = {h: ws.cell(row=r, column=i + 1).value for h, i in idx.items()}
            if not vals.get("Company"):
                continue
            vals.update(_sheet=sheet, _row=r, _seg=seg, _idx=idx)
            rows.append(vals)
    return rows


def load_log(path):
    log = {}
    if os.path.exists(path):
        with open(path, newline="", encoding="utf-8") as f:
            for rec in csv.DictReader(f):
                log.setdefault(rec["email"].lower(), []).append(rec)
    return log


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--workbook", required=True)
    ap.add_argument("--templates", required=True, help="templates.json produced with the approved copy")
    ap.add_argument("--stage", choices=list(STAGES), default="first")
    ap.add_argument("--limit", type=int, default=35, help="max emails this run (keep <= 40/day for a single mailbox)")
    ap.add_argument("--min-confidence", choices=["High", "Medium", "Low"], default="Medium")
    ap.add_argument("--segment", choices=["startup", "sme", "both"], default="both")
    ap.add_argument("--subject-index", type=int, default=-1, help="-1 = rotate the top 3 subject lines (A/B test)")
    ap.add_argument("--min-delay", type=int, default=60)
    ap.add_argument("--max-delay", type=int, default=150)
    ap.add_argument("--send", action="store_true", help="actually send (otherwise preview only)")
    ap.add_argument("--save-to-sent", default="", help="IMAP folder to store a copy in, e.g. INBOX.Sent (optional)")
    a = ap.parse_args()

    base = os.path.dirname(os.path.abspath(a.workbook))
    log_path = os.path.join(base, "send_log.csv")
    supp_path = os.path.join(base, "suppression.txt")
    prev_dir = os.path.join(base, "previews")
    os.makedirs(prev_dir, exist_ok=True)

    tpl = json.load(open(a.templates, encoding="utf-8"))
    signature, footer = tpl.get("signature", "").strip(), tpl.get("footer", "").strip()
    suppressed = set()
    if os.path.exists(supp_path):
        suppressed = {l.strip().lower() for l in open(supp_path, encoding="utf-8") if l.strip()}
    log = load_log(log_path)

    wb = load_workbook(a.workbook)
    stage = STAGES[a.stage]
    today = dt.date.today()
    queue = []
    for row in read_rows(wb):
        email = (row.get("Email to use") or "").strip()
        status = row.get("Status")
        if not email or email.lower() in suppressed or status in STOP_STATUSES:
            continue
        if a.segment != "both" and row["_seg"] != a.segment:
            continue
        if CONF_ORDER.get(row.get("Email Confidence") or "None", 3) > CONF_ORDER[a.min_confidence]:
            continue
        if status not in stage["needs"]:
            continue
        if stage["days_after"]:
            first = [x for x in log.get(email.lower(), []) if x["stage"] == "first"]
            if not first:
                continue
            sent_on = dt.date.fromisoformat(first[0]["date"])
            if (today - sent_on).days < stage["days_after"]:
                continue
        queue.append(row)
    queue.sort(key=lambda r: (CONF_ORDER.get(r.get("Email Confidence") or "None", 3), r["_sheet"], r["_row"]))
    queue = queue[: a.limit]
    print(f"{len(queue)} email(s) queued for stage '{a.stage}' ({'SEND' if a.send else 'PREVIEW ONLY'})")
    if not queue:
        return

    smtp = imap = None
    if a.send:
        pw = getpass.getpass(f"Password for {FROM_ADDR} (not stored): ")
        ctx = ssl.create_default_context()
        smtp = smtplib.SMTP_SSL(SMTP_HOST, SMTP_PORT, context=ctx)
        smtp.login(FROM_ADDR, pw)
        if a.save_to_sent:
            imap = imaplib.IMAP4_SSL(IMAP_HOST, IMAP_PORT, ssl_context=ctx)
            imap.login(FROM_ADDR, pw)
        del pw

    new_log = not os.path.exists(log_path)
    logf = open(log_path, "a", newline="", encoding="utf-8")
    lw = csv.writer(logf)
    if new_log:
        lw.writerow(["date", "time", "stage", "segment", "company", "first_name", "email", "subject", "message_id"])

    for n, row in enumerate(queue, 1):
        seg_tpl = tpl[row["_seg"]]
        email = row["Email to use"].strip()
        prior = log.get(email.lower(), [])
        if a.stage == "first":
            subs = seg_tpl["subject_lines"]
            subject = subs[a.subject_index] if a.subject_index >= 0 else subs[(n - 1) % min(3, len(subs))]
            subject = render(subject, row)
        else:
            subject = "Re: " + prior[0]["subject"] if prior else render(seg_tpl["subject_lines"][0], row)
        body = render(seg_tpl[stage["key"]], row)
        # Every message (first touch and follow-ups): sign-off in body, then signature, then CAN-SPAM/GDPR footer
        if signature and signature.splitlines()[0] not in body:
            body += "\n" + signature
        body += "\n\n" + render(footer if footer.startswith("--") else "--\n" + footer, row)

        # QA gate: never send an unfilled [placeholder] or {{merge tag}}
        leftovers = re.findall(r"\[[^\]]+\]|\{\{[^}]+\}\}", subject + "\n" + body)
        if leftovers:
            print(f"  [{n}] SKIPPED {row['Company']}: unfilled placeholder(s) {sorted(set(leftovers))[:4]}")
            if a.send:
                continue

        msg = EmailMessage()
        msg["From"] = formataddr((FROM_NAME, FROM_ADDR))
        msg["To"] = formataddr((f"{row['First Name']} {row.get('Last Name') or ''}".strip(), email))
        msg["Subject"] = subject
        msg["Date"] = formatdate(localtime=True)
        msg["Message-ID"] = make_msgid(domain="damasol.io")
        msg["Reply-To"] = FROM_ADDR
        msg["List-Unsubscribe"] = f"<mailto:{FROM_ADDR}?subject=unsubscribe>"
        if prior:
            refs = " ".join(x["message_id"] for x in prior)
            msg["In-Reply-To"] = prior[-1]["message_id"]
            msg["References"] = refs
        msg.set_content(body)

        safe = "".join(ch for ch in f"{row['_seg']}_{row['Company']}_{a.stage}" if ch.isalnum() or ch in "_-")[:80]
        with open(os.path.join(prev_dir, safe + ".eml"), "wb") as f:
            f.write(bytes(msg))

        if not a.send:
            continue
        try:
            smtp.send_message(msg)
        except smtplib.SMTPRecipientsRefused:
            print(f"  [{n}] REFUSED {email}; marking Bounced")
            _set_status(wb, row, "Bounced", None)
            wb.save(a.workbook)
            continue
        if imap:
            try:
                imap.append(a.save_to_sent, "\\Seen", imaplib.Time2Internaldate(time.time()), bytes(msg))
            except Exception as e:  # copy to Sent is best-effort
                print("  (could not save to Sent folder:", e, ")")
        now = dt.datetime.now()
        lw.writerow([now.date().isoformat(), now.strftime("%H:%M"), a.stage, row["_seg"], row["Company"], row["First Name"], email, subject, msg["Message-ID"]])
        logf.flush()
        _set_status(wb, row, stage["becomes"], now.date() if a.stage == "first" else None)
        wb.save(a.workbook)
        print(f"  [{n}/{len(queue)}] sent to {row['First Name']} at {row['Company']} <{email}>")
        if n < len(queue):
            time.sleep(random.randint(a.min_delay, a.max_delay))

    logf.close()
    if smtp:
        smtp.quit()
    if imap:
        imap.logout()
    print("Previews written to", prev_dir)


def _set_status(wb, row, status, date):
    ws = wb[row["_sheet"]]
    idx = row["_idx"]
    ws.cell(row=row["_row"], column=idx["Status"] + 1, value=status)
    if date:
        c = ws.cell(row=row["_row"], column=idx["Date Sent"] + 1, value=date)
        c.number_format = "yyyy-mm-dd"


if __name__ == "__main__":
    sys.exit(main())
