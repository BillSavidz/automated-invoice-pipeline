import os
import subprocess
import gspread
from oauth2client.service_account import ServiceAccountCredentials
from jinja2 import Template
from pydrive2.auth import GoogleAuth
from pydrive2.drive import GoogleDrive

# ---------- CONFIG ----------
SPREADSHEET_NAME = "Invoices"
SHEET_NAME = "Invoice_Data"
OUTPUT_DIR = "output"
TEMPLATE_FILE = "template.tex"

# ---------- AUTH ----------
scope = ["https://spreadsheets.google.com/feeds",
         "https://www.googleapis.com/auth/drive"]

creds = ServiceAccountCredentials.from_json_keyfile_name(
    "service_account.json", scope
)
client = gspread.authorize(creds)

# ---------- GOOGLE DRIVE AUTH SETUP (PERSISTENT + OFFLINE) ----------
gauth = GoogleAuth()

gauth.LoadClientConfigFile("client_secrets.json")

# Force offline access to get a refresh_token
gauth.settings["get_refresh_token"] = True
gauth.settings["access_type"] = "offline"
gauth.settings["approval_prompt"] = "force"

# Tells PyDrive to store credentials locally
gauth.LoadCredentialsFile("drive_credentials.json")

if gauth.credentials is None:
    gauth.LocalWebserverAuth()
elif gauth.access_token_expired:
    gauth.Refresh()
else:
    gauth.Authorize()

gauth.SaveCredentialsFile("drive_credentials.json")

drive = GoogleDrive(gauth)


DRIVE_FOLDER_ID = "18wGZA8UlZFKbjmUbMcl1TdhOBlMmZhq5"

# ---------- LOAD DATA ----------
print("🔹 Connecting to Google Sheets...")
sheet = client.open(SPREADSHEET_NAME).worksheet(SHEET_NAME)
records = sheet.get_all_records()
print(f"🔹 {len(records)} rows found.")

print("🔹 Loading LaTeX template...")
with open(TEMPLATE_FILE, encoding="utf-8") as f:
    latex_template = Template(f.read())

os.makedirs(OUTPUT_DIR, exist_ok=True)

# ---------- GENERATE ----------
print("\n🔹 Starting invoice generation...\n")

# Need this helper function to escape special characters and prevent LaTeX breaking on some user input (input containing \  {  }  %  $  &  #  _  or ^)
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


all_rows = sheet.get_all_values()
headers = all_rows[0]

for idx, row in enumerate(all_rows[1:], start=2):  # start=2 because row 1 is headers
    row_dict = dict(zip(headers, row))
    status = str(row_dict.get("Status", "")).strip()

    if status != "DRAFT":
        continue

    invoice_id = row_dict["Invoice_ID"]
    print(f"➡️ Generating invoice: {invoice_id}")

    tex_content = latex_template.render(
        invoice_id=latex_escape(row_dict["Invoice_ID"]),
        customer_name=latex_escape(row_dict["Customer_Name"]),
        period=latex_escape(row_dict["Period"]),
        description=latex_escape(row_dict["Description"]),
        amount=row_dict["Amount_GHS"],  # numeric, safe
        issue_date=latex_escape(row_dict["Issue_Date"]),
        due_date=latex_escape(row_dict["Due_Date"])
    )

    tex_file = os.path.join(OUTPUT_DIR, f"{invoice_id}.tex")

    print("   📝 Writing .tex file...")
    with open(tex_file, "w", encoding="utf-8") as f:
        f.write(tex_content)

    print("   ⚙️  Compiling with pdflatex...")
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

    print("   ☁️ Uploading to Google Drive...")

    pdf_path = os.path.join(OUTPUT_DIR, f"{invoice_id}.pdf")

    file_drive = drive.CreateFile({
        'title': f"{invoice_id}.pdf",
        'parents': [{'id': DRIVE_FOLDER_ID}]
    })

    file_drive.SetContentFile(pdf_path)
    file_drive.Upload()

    file_drive.InsertPermission({
        'type': 'anyone',
        'value': 'anyone',
        'role': 'reader'
    })

    public_link = file_drive['alternateLink']

    print(f"   ✅ Uploaded.")
    print(f"   🔗 Public link: {public_link}")

    # ---------- UPDATE SHEET ----------
    print("   📝 Updating Google Sheet...")

    sheet.update(f"I{idx}:J{idx}", [["INVOICE READY", public_link]])

    print("   ✅ Sheet updated.\n")

print("🎉 Invoice generation process completed.")