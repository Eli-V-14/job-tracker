"""Helpers for importing applications from a CSV saved from Excel or Google Sheets.

Everyone lays out their spreadsheet differently, so nothing here assumes a layout:
  1. find_header_row() looks for the row that looks most like column names (titles and summaries above it are skipped)
  2. guess_mapping() matches those column names against common synonyms
  3. the user confirms or fixes the guesses on the review screen before anything is saved
  4. clean_salary() / clean_date() / guess_status() turn messy cell values into what the tracker stores
"""
import csv
import io
import re
from datetime import datetime

# our field -> (label on the review screen, column names it usually goes by; earlier = better match)
FIELDS = {
    'company_name': ('Company', ['company name', 'company', 'employer', 'organization', 'organisation']),
    'job_title': ('Job title', ['job title', 'title', 'role', 'position', 'job']),
    'location': ('Location', ['location', 'city', 'office']),
    'status': ('Status', ['application status', 'status', 'stage', 'result']),
    'date_applied': ('Date applied', ['date applied', 'applied date', 'application date', 'date']),
    'salary_min': ('Salary min', ['salary min', 'min salary', 'minimum salary', 'salary low', 'salary from', 'salary']),
    'salary_max': ('Salary max', ['salary max', 'max salary', 'maximum salary', 'salary high', 'salary to']),
    'company_description': ('About the company / notes',
                            ['about the company', 'company description', 'description', 'notes', 'note', 'comments']),
    'interviewed': ('Interviewed (yes/no)', ['interviewed']),
}

# what a status in the file can be matched to; "rejected after interview" is stored as rejected + interviewed
STATUS_CHOICES = [
    ('applied', 'Applied'),
    ('interviewing', 'Interviewing'),
    ('offer', 'Offer'),
    ('rejected', 'Rejected'),
    ('rejected_after_interview', 'Rejected after interview'),
]

DATE_FORMATS = ['%Y-%m-%d', '%m/%d/%Y', '%m/%d/%y', '%m-%d-%Y', '%b %d, %Y', '%B %d, %Y', '%d %b %Y']


def decode(raw_bytes):
    # Google Sheets saves UTF-8; Excel on Windows sometimes saves the older cp1252 encoding
    try:
        return raw_bytes.decode('utf-8-sig')
    except UnicodeDecodeError:
        return raw_bytes.decode('cp1252', errors='replace')


def parse_rows(text):
    return list(csv.reader(io.StringIO(text)))


def normalize(text):
    # "Salary Min ($)" -> "salary min"
    return re.sub(r'[^a-z0-9]+', ' ', str(text).lower()).strip()


def match_score(header, synonyms):
    name = normalize(header)
    if not name:
        return 0
    best = 0
    for rank, synonym in enumerate(synonyms):
        if name == synonym:
            return 100 - rank  # exact match
        if re.search(rf'\b{re.escape(synonym)}\b', name):
            best = max(best, 50 - rank)  # whole word inside a longer name, e.g. "company" in "company (hq)"
    return best


def find_header_row(rows, scan=20):
    best_index, best_hits = 0, 0
    for index, row in enumerate(rows[:scan]):
        hits = sum(1 for cell in row if any(match_score(cell, synonyms) for _, synonyms in FIELDS.values()))
        if hits > best_hits:
            best_index, best_hits = index, hits
    return best_index


def guess_mapping(headers):
    # field -> column index; each column is used at most once
    mapping, used = {}, set()
    for field, (_, synonyms) in FIELDS.items():
        scored = [(match_score(header, synonyms), -index) for index, header in enumerate(headers) if index not in used]
        score, negative_index = max(scored, default=(0, 0))
        if score:
            mapping[field] = -negative_index
            used.add(-negative_index)
    return mapping


def clean_salary(value):
    # "$124,127.00" -> "124127", "$80k" -> "80000", "Not Available" -> ""
    text = str(value).lower().replace(',', '')
    match = re.search(r'\d+(\.\d+)?', text)
    if not match:
        return ''
    number = float(match.group())
    if number < 1000 and 'k' in text:
        number *= 1000
    return str(int(number))


def clean_date(value):
    # "9/13/2026" -> "2026-09-13"; anything unreadable -> ""
    text = str(value).strip()
    for candidate in (text, text.split(' ')[0]):  # also try without a time like "9/13/2026 0:00:00"
        for date_format in DATE_FORMATS:
            try:
                return datetime.strptime(candidate, date_format).date().isoformat()
            except ValueError:
                pass
    return ''


def guess_status(value):
    text = normalize(value)
    if any(word in text for word in ('reject', 'declin', 'not selected', 'no longer', 'not moving')):
        return 'rejected_after_interview' if 'interview' in text else 'rejected'
    if any(word in text for word in ('offer', 'accept', 'hired')):
        return 'offer'
    if any(word in text for word in ('interview', 'screen', 'assessment', 'task', 'final', 'onsite')):
        return 'interviewing'
    return 'applied'


def build_application(row, mapping, status_map):
    def get(field):
        index = mapping.get(field)
        return row[index].strip() if index is not None and index < len(row) else ''

    raw_status = get('status')
    status = status_map.get(raw_status) or guess_status(raw_status)
    interviewed = (status in ('interviewing', 'offer', 'rejected_after_interview')
                   or normalize(get('interviewed')) in ('yes', 'y', 'true', '1'))
    if status == 'rejected_after_interview':
        status = 'rejected'

    application = {
        'company_name': get('company_name'),
        'job_title': get('job_title'),
        'location': get('location'),
        'company_description': get('company_description'),
        'salary_min': clean_salary(get('salary_min')),
        'salary_max': clean_salary(get('salary_max')),
        'date_applied': clean_date(get('date_applied')),
        'status': status,
    }
    if interviewed:
        application['interviewed'] = '1'
    return application


# ---------- export ----------

EXPORT_COLUMNS = [
    ('Company Name', 'company_name'),
    ('Job Title', 'job_title'),
    ('Location', 'location'),
    ('Status', 'status'),
    ('Date Applied', 'date_applied'),
    ('Salary Min', 'salary_min'),
    ('Salary Max', 'salary_max'),
    ('Interviewed', 'interviewed'),
    ('About the Company', 'company_description'),
]


def safe_cell(value):
    # a cell starting with = + - @ would run as a formula in Excel/Sheets, so make it plain text
    value = str(value)
    return "'" + value if value[:1] in ('=', '+', '-', '@') else value


def to_csv(applications):
    # column names match the import synonyms, so an exported file imports back with no fixing
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow([label for label, _ in EXPORT_COLUMNS])
    for application in applications:
        row = []
        for _, field in EXPORT_COLUMNS:
            if field == 'interviewed':
                row.append('yes' if application.get('interviewed') == '1' else '')
            else:
                row.append(safe_cell(application.get(field, '')))
        writer.writerow(row)
    return '﻿' + out.getvalue()  # the BOM tells Excel the file is UTF-8
