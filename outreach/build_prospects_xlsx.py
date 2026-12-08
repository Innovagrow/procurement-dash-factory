"""Build the Damasol US outreach prospect workbook.

Usage:
    python outreach/build_prospects_xlsx.py <startups.json> <smes.json> <out.xlsx> [templates.json]

Each input JSON is the result of the prospect-research workflow:
    {"stats": {...}, "records": [...], "reserve": [...], "dropped": [...]}
Also writes a mail-merge CSV (one row per contact) next to the workbook.
"""
import csv
import json
import os
import re
import sys

from openpyxl import Workbook
from openpyxl.comments import Comment
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.datavalidation import DataValidation

FONT = "Arial"
HDR_FILL = PatternFill("solid", fgColor="1F3864")
HDR_FONT = Font(name=FONT, bold=True, color="FFFFFF", size=10)
BODY_FONT = Font(name=FONT, size=10)
LINK_FONT = Font(name=FONT, size=10, color="0563C1", underline="single")
INPUT_FILL = PatternFill("solid", fgColor="FFF2CC")  # cells the user updates (Status, Date Sent, Notes)
CONF_FILL = {
    "High": PatternFill("solid", fgColor="C6EFCE"),
    "Medium": PatternFill("solid", fgColor="FFEB9C"),
    "Low": PatternFill("solid", fgColor="F8CBAD"),
    "None": PatternFill("solid", fgColor="D9D9D9"),
}
THIN = Side(style="thin", color="BFBFBF")
BORDER = Border(left=THIN, right=THIN, top=THIN, bottom=THIN)

STATUSES = ["Not sent", "Sent", "Follow-up 1 sent", "Follow-up 2 sent", "Replied",
            "Interested", "Meeting booked", "Not interested", "Unsubscribed", "Bounced"]

# (header, record key or callable, width, is_url)
COLUMNS = [
    ("#", None, 5, False),
    ("Segment", "segment", 9, False),
    ("Company", "company_short", 24, False),
    ("Legal / Full Name", "company_name", 26, False),
    ("Website", "website", 26, True),
    ("Industry", "industry", 22, False),
    ("City", "city", 14, False),
    ("State", "state", 6, False),
    ("Founded", "founded_year", 8, False),
    ("Employees (est.)", "employee_estimate", 12, False),
    ("Stage / Size", "stage_or_size_note", 26, False),
    ("What they do", "description", 40, False),
    ("First Name", "contact_first_name", 12, False),
    ("Last Name", "contact_last_name", 14, False),
    ("Title", "contact_title", 20, False),
    ("Email to use", "contact_email", 30, False),
    ("Email Type", "email_type", 22, False),
    ("Email Confidence", "email_confidence", 11, False),
    ("Email Source URL", "email_source_url", 30, True),
    ("Email Evidence", "email_evidence", 30, False),
    ("Generic Inbox", "generic_email", 24, False),
    ("Contact Source URL", "contact_source_url", 30, True),
    ("LinkedIn", "contact_linkedin_url", 26, True),
    ("Personalization Hook", "hook_sentence", 50, False),
    ("Hook Source URL", "hook_source_url", 30, True),
    ("Secondary Contact", "secondary_contact", 30, False),
    ("MX OK", "mx_ok", 7, False),
    ("Verification Notes", "verification_notes", 40, False),
    ("Status", "_status", 16, False),
    ("Date Sent", "_date", 11, False),
    ("Notes", "_notes", 30, False),
]


LEGAL_SUFFIX = re.compile(r",?\s+(Inc\.?|LLC|L\.L\.C\.|Corp\.?|Corporation|Company|Co\.|Ltd\.?|PBC|P\.B\.C\.|PLLC|LLP|PC|P\.C\.)$", re.I)
HAS_LEGAL = re.compile(r"\b(Inc\.?|LLC|Corp\.?|Corporation|Co\.|Ltd\.?|PC|dba)\b", re.I)


def _clean(name):
    name = re.sub(r"\s+(dba|d/b/a)\s+.*$", "", name, flags=re.I).split(" | ")[0].strip()
    prev = None
    while prev != name:
        prev, name = name, LEGAL_SUFFIX.sub("", name).strip()
    return name


def short_name(full, hook=""):
    """Everyday company name for {{Company}}: no Inc./LLC, and the same brand the hook sentence uses.

    Handles both 'Legal Inc. (Brand)' and 'Brand (Legal Entity, Inc.)' conventions; the hook decides when it can.
    """
    full = (full or "").strip()
    hook_l = (hook or "").lower()
    m = re.match(r"^(.*?)\s*\(([^)]+)\)\s*$", full)
    if not m:
        return _clean(full)
    outer, inner = m.group(1).strip(), m.group(2).strip()
    dba = re.search(r"(?:dba|d/b/a|doing business as)\s+(.+)$", inner, re.I)
    cands = ([dba.group(1).strip()] if dba else []) + [_clean(outer), _clean(inner)]
    cands = [c for c in cands if c and not c.lower().startswith("formerly")]
    for c in cands:                                   # 1) full name appears in the hook
        if re.search(r"(?<![a-z])" + re.escape(c.lower()) + r"(?![a-z])", hook_l):
            return c
    for c in cands:                                   # 2) its first distinctive word appears in the hook
        w = c.split()[0].lower()
        if len(w) > 2 and re.search(r"(?<![a-z])" + re.escape(w) + r"(?![a-z])", hook_l):
            return c
    if inner.lower().startswith("formerly") or HAS_LEGAL.search(inner):
        return _clean(outer)                          # Brand (Legal Entity, Inc.)
    if len(inner) <= 5 and inner.isupper():
        return _clean(outer)                          # Name (ABBR)
    if inner.lower().startswith(_clean(outer).lower()):
        return _clean(outer)                          # PIRL (PIRL Network)
    return _clean(inner)                              # Legal Name Inc. (Brand)


# Hand-checked exceptions where the rule picks an awkward name
SHORT_NAME_OVERRIDES = {
    "Klein's Kosher Pickle Company (Mrs. Klein's Pickles)": "Mrs. Klein's Pickles",
}


def load(path):
    with open(path, encoding="utf-8") as f:
        d = json.load(f)
    for key in ("records", "reserve", "dropped"):
        for rec in d.get(key, []):
            full = rec.get("company_name")
            rec["company_short"] = (rec.get("company_short_override") or SHORT_NAME_OVERRIDES.get(full)
                                   or short_name(full, rec.get("hook_sentence", "")))
    return d


def cell_value(rec, key):
    if key == "_status":
        return "Not sent"
    if key in ("_date", "_notes"):
        return None
    v = rec.get(key)
    if isinstance(v, bool):
        return "Yes" if v else "No"
    if v in ("", None):
        return None
    return v


def write_table(ws, records, with_tracking=True, extra_cols=None):
    cols = list(COLUMNS) + (extra_cols or [])
    if not with_tracking:
        cols = [c for c in cols if c[1] not in ("_status", "_date", "_notes")]
    for ci, (hdr, _, width, _) in enumerate(cols, 1):
        c = ws.cell(row=1, column=ci, value=hdr)
        c.font, c.fill, c.border = HDR_FONT, HDR_FILL, BORDER
        c.alignment = Alignment(wrap_text=True, vertical="center", horizontal="center")
        ws.column_dimensions[get_column_letter(ci)].width = width
    ws.row_dimensions[1].height = 30
    for ri, rec in enumerate(records, 2):
        for ci, (hdr, key, _, is_url) in enumerate(cols, 1):
            v = ri - 1 if key is None else cell_value(rec, key)
            c = ws.cell(row=ri, column=ci, value=v)
            c.font, c.border = BODY_FONT, BORDER
            c.alignment = Alignment(vertical="top", wrap_text=hdr in ("What they do", "Personalization Hook", "Verification Notes", "Email Evidence", "Stage / Size"))
            if is_url and isinstance(v, str) and v.startswith("http"):
                c.hyperlink = v
                c.font = LINK_FONT
            if hdr == "Email Confidence" and v in CONF_FILL:
                c.fill = CONF_FILL[v]
            if key in ("_status", "_date", "_notes"):
                c.fill = INPUT_FILL
            if key == "_date":
                c.number_format = "yyyy-mm-dd"
    last = max(len(records) + 1, 2)
    ws.freeze_panes = "D2"
    ws.auto_filter.ref = f"A1:{get_column_letter(len(cols))}{last}"
    if with_tracking:
        status_col = get_column_letter([c[0] for c in cols].index("Status") + 1)
        dv = DataValidation(type="list", formula1='"' + ",".join(STATUSES) + '"', allow_blank=True)
        dv.error, dv.errorTitle = "Pick a status from the list", "Invalid status"
        ws.add_data_validation(dv)
        dv.add(f"{status_col}2:{status_col}{max(last, 300)}")
        date_col = get_column_letter([c[0] for c in cols].index("Date Sent") + 1)
        ddv = DataValidation(type="date", operator="greaterThan", formula1="DATE(2026,1,1)", allow_blank=True)
        ws.add_data_validation(ddv)
        ddv.add(f"{date_col}2:{date_col}{max(last, 300)}")
    return cols


def summary_sheet(wb, sheet_names):
    ws = wb.create_sheet("Summary", 0)
    ws["A1"] = "Damasol US Outreach: Prospect Summary"
    ws["A1"].font = Font(name=FONT, bold=True, size=14, color="1F3864")
    hdrs = ["Metric"] + sheet_names + ["Total"]
    for ci, h in enumerate(hdrs, 1):
        c = ws.cell(row=3, column=ci, value=h)
        c.font, c.fill, c.border = HDR_FONT, HDR_FILL, BORDER
    # Column letters on the data sheets (same layout on each)
    names = [c[0] for c in COLUMNS]
    conf = get_column_letter(names.index("Email Confidence") + 1)
    stat = get_column_letter(names.index("Status") + 1)
    comp = get_column_letter(names.index("Company") + 1)
    rows = [
        ("Companies", lambda s: f"=COUNTA('{s}'!{comp}2:{comp}1000)"),
        ("Email confidence: High (published by the company/person)", lambda s: f"=COUNTIF('{s}'!{conf}2:{conf}1000,\"High\")"),
        ("Email confidence: Medium (pattern proven by another address at same domain)", lambda s: f"=COUNTIF('{s}'!{conf}2:{conf}1000,\"Medium\")"),
        ("Email confidence: Low (generic inbox or format-site pattern)", lambda s: f"=COUNTIF('{s}'!{conf}2:{conf}1000,\"Low\")"),
        ("No usable email", lambda s: f"=COUNTIF('{s}'!{conf}2:{conf}1000,\"None\")"),
    ] + [(f"Status: {st}", (lambda st: lambda s: f"=COUNTIF('{s}'!{stat}2:{stat}1000,\"{st}\")")(st)) for st in STATUSES]
    for ri, (label, fn) in enumerate(rows, 4):
        ws.cell(row=ri, column=1, value=label).font = BODY_FONT
        for si, s in enumerate(sheet_names, 2):
            c = ws.cell(row=ri, column=si, value=fn(s))
            c.font, c.border = BODY_FONT, BORDER
        tc = ws.cell(row=ri, column=len(sheet_names) + 2,
                     value=f"=SUM({get_column_letter(2)}{ri}:{get_column_letter(len(sheet_names) + 1)}{ri})")
        tc.font, tc.border = Font(name=FONT, size=10, bold=True), BORDER
        ws.cell(row=ri, column=1).border = BORDER
    r = 4 + len(rows) + 1
    ws.cell(row=r, column=1, value="Reply rate: any reply (Replied, Interested, Meeting booked, Not interested) / contacts emailed").font = BODY_FONT
    tot = get_column_letter(len(sheet_names) + 2)
    sent_rows = [4 + 5 + STATUSES.index(s) for s in ("Sent", "Follow-up 1 sent", "Follow-up 2 sent", "Replied", "Interested", "Meeting booked", "Not interested", "Unsubscribed")]
    reply_rows = [4 + 5 + STATUSES.index(s) for s in ("Replied", "Interested", "Meeting booked", "Not interested")]
    sent_expr = "+".join(f"{tot}{x}" for x in sent_rows)
    reply_expr = "+".join(f"{tot}{x}" for x in reply_rows)
    c = ws.cell(row=r, column=len(sheet_names) + 2, value=f"=IF(({sent_expr})=0,0,({reply_expr})/({sent_expr}))")
    c.number_format = "0.0%"
    c.font = Font(name=FONT, size=10, bold=True)
    ws.cell(row=r + 1, column=1, value="Counts update automatically as you change the Status column on each list.").font = Font(name=FONT, size=9, italic=True, color="595959")
    ws.column_dimensions["A"].width = 70
    for i in range(2, len(sheet_names) + 3):
        ws.column_dimensions[get_column_letter(i)].width = 14


def readme_sheet(wb):
    ws = wb.create_sheet("README")
    lines = [
        ("How to use this workbook", True),
        ("Startups / SMEs: the 100 + 100 verified prospects. Rows are sorted best email first (High, then Medium, then Low).", False),
        ("Yellow cells (Status, Date Sent, Notes) are the only cells you edit. Status has a dropdown; the Summary tab counts update automatically.", False),
        ("Reserve: extra verified companies to swap in for bounces or opt-outs. Excluded (audit): records the verifier rejected, with the reason.", False),
        ("", False),
        ("Email Confidence", True),
        ("High: the exact address is published on the page in 'Email Source URL' (company site, press release, official directory).", False),
        ("Medium: the address follows a format proven by another published address at the same domain (see 'Email Evidence'). Usually correct, not guaranteed.", False),
        ("Low: a generic company inbox (info@, hello@...) or a format taken from an email-format website. Send to these last, and expect lower reply rates.", False),
        ("No address was guessed blindly. Every address traces to a public source URL in the row.", False),
        ("", False),
        ("Before sending (protects the damasol.io domain)", True),
        ("1. Run the 'Email to use' column through an email verifier (e.g. NeverBounce, ZeroBounce, Hunter) and set Status = Bounced for invalid rows.", False),
        ("2. Send at most 30-40 first-touch emails per day from jordan.t@damasol.io, spread across the working day (US Eastern 8:00-11:00 performs best).", False),
        ("3. Stop and fix if the bounce rate goes above ~3% or anyone marks it as spam.", False),
        ("4. Honor every opt-out immediately and permanently (Status = Unsubscribed). Required by US CAN-SPAM and GDPR (Damasol is an EU company).", False),
        ("", False),
        ("Personal data notice", True),
        ("This file contains business contact details of real people collected from public sources for B2B outreach under legitimate interest (GDPR Art. 6(1)(f)).", False),
        ("Keep it private: do not upload it to public places (the git repository for this project is public, so this file is deliberately git-ignored). Delete rows on request.", False),
    ]
    for i, (t, bold) in enumerate(lines, 1):
        c = ws.cell(row=i, column=1, value=t)
        c.font = Font(name=FONT, size=11 if bold else 10, bold=bold, color="1F3864" if bold else "000000")
        c.alignment = Alignment(wrap_text=True, vertical="top")
    ws.column_dimensions["A"].width = 140


def templates_sheet(wb, tpl):
    ws = wb.create_sheet("Email Templates")
    ws.column_dimensions["A"].width = 22
    ws.column_dimensions["B"].width = 110
    r = 1
    def put(label, text, bold=False):
        nonlocal r
        a = ws.cell(row=r, column=1, value=label)
        a.font = Font(name=FONT, size=10, bold=True)
        a.alignment = Alignment(vertical="top")
        b = ws.cell(row=r, column=2, value=text)
        b.font = Font(name=FONT, size=10, bold=bold)
        b.alignment = Alignment(wrap_text=True, vertical="top")
        if isinstance(text, str):
            ws.row_dimensions[r].height = min(409, max(15, 13 * (text.count("\n") + 1 + len(text) // 120)))
        r += 1
    for seg, key in (("STARTUP", "startup"), ("SME", "sme")):
        s = tpl.get(key, {})
        put(f"{seg} variant", "", True)
        put("Subject options", "\n".join(s.get("subject_lines", [])))
        put("Email 1 (day 0)", s.get("body", ""))
        put("Follow-up 1 (day 4)", s.get("follow_up_1", ""))
        put("Follow-up 2 (day 10)", s.get("follow_up_2", ""))
        put("KPIs measured", "\n".join(f"{k.get('area')}: {k.get('kpi')}: {k.get('what_they_get')}" for k in s.get("kpis", [])))
        r += 1
    put("Signature", tpl.get("signature", ""))
    put("Footer", tpl.get("footer", ""))
    put("To confirm", "\n".join(f"- {p}" for p in tpl.get("placeholders_to_confirm", [])))


def main():
    st_path, sme_path, out = sys.argv[1:4]
    tpl = load(sys.argv[4]) if len(sys.argv) > 4 else None
    st, sme = load(st_path), load(sme_path)
    wb = Workbook()
    wb.remove(wb.active)
    ws = wb.create_sheet("Startups"); write_table(ws, st["records"])
    ws = wb.create_sheet("SMEs"); write_table(ws, sme["records"])
    summary_sheet(wb, ["Startups", "SMEs"])
    ws = wb.create_sheet("Reserve"); write_table(ws, st.get("reserve", []) + sme.get("reserve", []))
    ws = wb.create_sheet("Excluded (audit)"); write_table(ws, st.get("dropped", []) + sme.get("dropped", []), with_tracking=False)
    if tpl:
        templates_sheet(wb, tpl)
    readme_sheet(wb)
    wb.save(out)

    # Mail-merge CSV: only rows that have an address
    csv_path = os.path.splitext(out)[0] + "_mailmerge.csv"
    with open(csv_path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["Segment", "FirstName", "LastName", "Title", "Email", "EmailConfidence", "Company", "Hook", "Website"])
        for rec in st["records"] + sme["records"]:
            if rec.get("contact_email"):
                w.writerow([rec.get("segment"), rec.get("contact_first_name"), rec.get("contact_last_name"), rec.get("contact_title"),
                            rec.get("contact_email"), rec.get("email_confidence"), rec.get("company_short"), rec.get("hook_sentence"), rec.get("website")])
    print(json.dumps({"xlsx": out, "csv": csv_path, "startups": len(st["records"]), "smes": len(sme["records"]),
                      "reserve": len(st.get("reserve", [])) + len(sme.get("reserve", [])),
                      "dropped": len(st.get("dropped", [])) + len(sme.get("dropped", []))}))


if __name__ == "__main__":
    main()
