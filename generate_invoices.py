import os
import subprocess
from collections import defaultdict

import gspread
from oauth2client.service_account import ServiceAccountCredentials
from jinja2 import Template

from pydrive2.auth import GoogleAuth
from pydrive2.drive import GoogleDrive
import shutil


# Config
# ----------------------------------------------------

DRIVE_FOLDER_ID = "1RYpBMWBmlzkzuy6rfAozsLm5iqjm80q7"  # Invoices folder
SPREADSHEET_NAME = "invoice-requests"
SHEET_NAME = "Invoice_Data"
OUTPUT_DIR = "output"
TEMPLATE_FILE = "template.tex"

VAT_RATE = 0.15  # 15% VAT (currently disabled below)


# Latex escaping
# ----------------------------------------------------

def latex_escape(text):
    if text is None:
        return ""

    replacements = {
        "\\": r"\textbackslash{}",
        "&": r"\&",
        "%": r"\%",
        "$": r"\$",
        "#": r"\#",
        "_": r"\_",
        "{": r"\{",
        "}": r"\}",
        "^": r"\^{}",
        "~": r"\~{}",
    }

    for char, escaped in replacements.items():
        text = text.replace(char, escaped)

    return text


# ============================================================
# GOOGLE SHEETS AUTH (SERVICE ACCOUNT)
# ============================================================

print("🔹 Connecting to Google Sheets...")

scope = [
    "https://spreadsheets.google.com/feeds",
    "https://www.googleapis.com/auth/drive",
]

creds = ServiceAccountCredentials.from_json_keyfile_name(
    "service_account.json",
    scope
)

client = gspread.authorize(creds)
sheet = client.open(SPREADSHEET_NAME).worksheet(SHEET_NAME)

all_rows = sheet.get_all_values()
headers = all_rows[0]

print(f"🔹 {len(all_rows) - 1} rows found.")


# ============================================================
# GOOGLE DRIVE AUTH (SELF-HEALING OAUTH)
# Fixes invalid_grant / revoked token automatically
# ============================================================

print("🔐 Authenticating Google Drive...")

gauth = GoogleAuth()
gauth.LoadClientConfigFile("client_secrets.json")

# Ensure refresh token is always requested
gauth.settings["get_refresh_token"] = True
gauth.settings["access_type"] = "offline"
gauth.settings["approval_prompt"] = "force"

try:
    gauth.LoadCredentialsFile("drive_credentials.json")

    if gauth.credentials is None:
        raise Exception("No credentials found")

    if gauth.access_token_expired:
        gauth.Refresh()
    else:
        gauth.Authorize()

except Exception:
    # Token expired, revoked, or corrupted
    print("⚠️ Drive token invalid. Re-authenticating...")

    if os.path.exists("drive_credentials.json"):
        os.remove("drive_credentials.json")

    gauth.LocalWebserverAuth()

# Save fresh credentials
gauth.SaveCredentialsFile("drive_credentials.json")
drive = GoogleDrive(gauth)

print("✅ Google Drive authenticated.\n")


# Load LaTeX template
# ----------------------------------------------

print("🔹 Loading LaTeX template...")

with open(TEMPLATE_FILE, encoding="utf-8") as f:
    latex_template = Template(f.read())

os.makedirs(OUTPUT_DIR, exist_ok=True)


# Group rows by invoice ID
# ----------------------------------------------

print("\n🔹 Grouping line items by Invoice_ID...\n")

invoices = defaultdict(list)

for idx, row in enumerate(all_rows[1:], start=2):
    row_dict = dict(zip(headers, row))

    if row_dict.get("Status", "").strip() != "Draft":
        continue

    invoices[row_dict["Invoice_ID"]].append((idx, row_dict))


# Generate invoices
# ----------------------------------------------

for invoice_id, invoice_rows in invoices.items():
    print(f"➡️ Generating invoice: {invoice_id}")

    first_row = invoice_rows[0][1]

    customer_name = latex_escape(first_row["Customer_Name"])
    customer_address = latex_escape(first_row["Billing_address"])
    period = latex_escape(first_row["Valid_Until"])
    issue_date = latex_escape(first_row["Issue_Date"])
    due_date = latex_escape(first_row["Due_Date"])

    # Build line items
    # ------------------------------
    line_items = []
    subtotal = 0.0

    for _, row in invoice_rows:
        desc = latex_escape(row["Description"])

        try:
            amount = float(row["Amount_GHS"])
        except ValueError:
            print(f"❌ Invalid amount in invoice {invoice_id}: {row['Amount_GHS']}")
            continue

        subtotal += amount
        line_items.append((desc, amount))

    # VAT currently disabled
    vat_amount = 0  # round(subtotal * VAT_RATE, 2)
    total_amount = round(subtotal + vat_amount, 2)

    # Render LaTeX
    # ------------------------------
    tex_content = latex_template.render(
        invoice_id=latex_escape(invoice_id),
        customer_name=customer_name,
        customer_address=customer_address,
        period=period,
        issue_date=issue_date,
        due_date=due_date,
        line_items=line_items,
        subtotal=subtotal,
        vat_amount=vat_amount,
        total=total_amount
    )

    tex_file = os.path.join(OUTPUT_DIR, f"{invoice_id}.tex")

    print("   📝 Writing .tex file...")
    with open(tex_file, "w", encoding="utf-8") as f:
        f.write(tex_content)

    print("   ⚙️  Compiling PDF...")
    result = subprocess.run(
        [
            "pdflatex",
            "-interaction=nonstopmode",
            "-output-directory",
            OUTPUT_DIR,
            tex_file,
        ],
        text=True,
        capture_output=True
    )

    if result.returncode != 0:
        print(f"   ❌ LaTeX error for {invoice_id}")
        print(result.stdout)
        continue

    # Upload to Drive
    # -----------------------------------------------

    print("   ☁️ Uploading to Google Drive...")

    pdf_path = os.path.join(OUTPUT_DIR, f"{invoice_id}.pdf")

    file_drive = drive.CreateFile({
        "title": f"{invoice_id}.pdf",
        "parents": [{"id": DRIVE_FOLDER_ID}]
    })

    file_drive.SetContentFile(pdf_path)
    file_drive.Upload()

    # Make public
    file_drive.InsertPermission({
        "type": "anyone",
        "value": "anyone",
        "role": "reader"
    })

    # PDF link
    file_id = file_drive["id"]
    short_link = f"https://drive.google.com/open?id={file_id}"

    print(f"   🔗 Public link: {short_link}")

    # Update sheet
    # -------------------------------------------

    print("   📝 Updating Google Sheet...")

    for row_idx, _ in invoice_rows:
        sheet.update(
            f"I{row_idx}:J{row_idx}",
            [["Invoice Ready", short_link]]
        )

    print("   ✅ Sheet updated.\n")

print("🎉 Invoice generation complete.")


# Organize PDFs into output/invoices (just to put all the PDFs into one place and ignore the .tex and junk files)
# ----------------------------------------------------
# Left commented intentionally due to PermissionError during runtime.
# This is usually caused by PDF being open in a viewer or Windows file lock.

# print("📁 Organizing PDFs...")

# invoice_dir = os.path.join(OUTPUT_DIR, "invoices")
# os.makedirs(invoice_dir, exist_ok=True)

# moved = 0

# for file in os.listdir(OUTPUT_DIR):
#     if file.lower().endswith(".pdf"):
#         src = os.path.join(OUTPUT_DIR, file)
#         dst = os.path.join(invoice_dir, file)

#         if src != dst:
#             shutil.move(src, dst)
#             moved += 1

# print(f"📦 {moved} PDFs moved into {invoice_dir}")