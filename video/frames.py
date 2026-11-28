from PIL import Image, ImageDraw, ImageFont
import os

W, H = 1280, 720
BG = (10, 12, 18)
CARD = (18, 22, 34)
BORDER = (255, 255, 255, 23)
TEXT = (228, 231, 239)
MUTED = (165, 174, 192)
ACCENT = (140, 114, 245)
GREEN = (74, 222, 128)
CYAN = (0, 245, 255)
FONT = "C:/Windows/Fonts/consola.ttf"
FONT_BOLD = "C:/Windows/Fonts/consolab.ttf"

OUT = r"C:\Users\Owner\openkold\video\frames"
os.makedirs(OUT, exist_ok=True)

def font(size, bold=False):
    try:
        return ImageFont.truetype(FONT_BOLD if bold else FONT, size)
    except:
        return ImageFont.load_default()

def new_frame():
    img = Image.new('RGB', (W, H), BG)
    return img, ImageDraw.Draw(img)

def browser_frame(d, url, title=""):
    """Draw browser chrome."""
    d.rectangle([0, 0, W, 48], fill=(32, 35, 48))
    # Traffic lights
    for i, c in enumerate([(255,95,86), (255,189,46), (39,201,63)]):
        d.ellipse([20 + i*24, 16, 36 + i*24, 32], fill=c)
    # URL bar
    d.rounded_rectangle([100, 10, W-100, 38], radius=6, fill=(20, 22, 32), outline=(255,255,255,30))
    d.text((115, 17), url, fill=MUTED, font=font(14))

def terminal_frame(d, title="Terminal"):
    """Draw terminal chrome."""
    d.rectangle([0, 0, W, 36], fill=(40, 42, 54))
    d.text((16, 8), title, fill=MUTED, font=font(13))

def save(img, name):
    img.save(os.path.join(OUT, name), quality=95)
    print(f"  {name}")

# --- Frame 1: Landing page ---
img, d = new_frame()
browser_frame(d, "koldemail.com")
d.text((W//2, 150), "KoldEmail CRM", fill=ACCENT, font=font(48, True), anchor="mm")
d.text((W//2, 210), "Self-hosted CRM for small businesses.", fill=TEXT, font=font(22), anchor="mm")
d.text((W//2, 250), "SMS campaigns, 2-way conversations, form webhooks.", fill=MUTED, font=font(16), anchor="mm")
# Fork button
d.rounded_rectangle([W//2-160, 320, W//2-10, 370], radius=8, fill=ACCENT)
d.text((W//2-85, 345), "Fork on GitHub", fill=(255,255,255), font=font(16, True), anchor="mm")
# Download button
d.rounded_rectangle([W//2+10, 320, W//2+160, 370], radius=8, outline=ACCENT, width=2)
d.text((W//2+85, 345), "Download ZIP", fill=ACCENT, font=font(16, True), anchor="mm")
# Feature cards
labels = ["📇 Contacts", "📤 SMS Campaigns", "💬 Conversations", "🔗 Form Webhooks"]
for i, label in enumerate(labels):
    x = 140 + i * 260
    d.rounded_rectangle([x, 450, x+220, 540], radius=10, fill=CARD, outline=BORDER)
    d.text((x+110, 495), label, fill=TEXT, font=font(15), anchor="mm")
save(img, "01_landing.png")

# --- Frame 2: GitHub repo ---
img, d = new_frame()
browser_frame(d, "github.com/karston-cpu/koldemail")
d.text((60, 80), "karston-cpu / koldemail", fill=TEXT, font=font(22, True))
d.text((60, 115), "Self-hosted CRM with SMS campaigns, conversations, and form webhooks.", fill=MUTED, font=font(14))
# Green Code button
d.rounded_rectangle([60, 160, 200, 200], radius=6, fill=(35, 134, 54))
d.text((130, 180), "< >  Code", fill=(255,255,255), font=font(14, True), anchor="mm")
# Clone URL
d.rounded_rectangle([220, 160, 700, 200], radius=6, fill=(13, 17, 23), outline=BORDER)
d.text((235, 173), "https://github.com/karston-cpu/koldemail.git", fill=CYAN, font=font(13))
# Files
files = [("📁", "app"), ("📄", ".env.example"), ("📄", "docker-compose.yml"), ("📄", "Dockerfile"), ("📄", "README.md"), ("📄", "requirements.txt")]
for i, (icon, name) in enumerate(files):
    y = 240 + i * 45
    d.text((60, y), icon, fill=TEXT, font=font(16))
    d.text((95, y), name, fill=CYAN if name == "app" else TEXT, font=font(15))
save(img, "02_github.png")

# --- Frame 3: Terminal - git clone ---
img, d = new_frame()
terminal_frame(d, "PowerShell")
lines = [
    ("PS C:\\> ", GREEN, "git clone https://github.com/karston-cpu/koldemail.git", TEXT),
    ("", None, "Cloning into 'koldemail'...", MUTED),
    ("", None, "remote: Enumerating objects: 42, done.", MUTED),
    ("", None, "Receiving objects: 100% (42/42), done.", MUTED),
    ("PS C:\\> ", GREEN, "cd koldemail", TEXT),
    ("PS C:\\koldemail> ", GREEN, "", TEXT),
]
y = 60
for prompt, pc, cmd, cc in lines:
    if prompt:
        d.text((30, y), prompt, fill=pc, font=font(15))
        d.text((30 + len(prompt) * 9, y), cmd, fill=cc, font=font(15))
    else:
        d.text((30, y), cmd, fill=cc, font=font(15))
    y += 32
save(img, "03_clone.png")

# --- Frame 4: .env file ---
img, d = new_frame()
terminal_frame(d, "Notepad — .env")
d.text((30, 50), "# KoldEmail CRM configuration", fill=MUTED, font=font(14))
env_lines = [
    ("SECRET_KEY=", "change-me-to-a-random-string", TEXT),
    ("", "", None),
    ("# Twilio", "", MUTED),
    ("TWILIO_ACCOUNT_SID=", "ACxxxxxxxxxxxxxxxxxxxxxxxx", CYAN),
    ("TWILIO_AUTH_TOKEN=", "your_auth_token_here", CYAN),
    ("TWILIO_PHONE_NUMBER=", "+15551234567", CYAN),
]
y = 85
for key, val, color in env_lines:
    if key:
        d.text((30, y), key, fill=TEXT, font=font(15))
        if val:
            d.text((30 + len(key) * 9, y), val, fill=color, font=font(15))
    elif key == "" and val:
        d.text((30, y), val, fill=color, font=font(15))
    else:
        d.text((30, y), key, fill=MUTED, font=font(14))
    y += 30
save(img, "04_env.png")

# --- Frame 5: Terminal - docker compose up ---
img, d = new_frame()
terminal_frame(d, "PowerShell")
lines = [
    ("PS C:\\koldemail> ", GREEN, "docker compose up -d", TEXT),
    ("", None, "", None),
    ("", None, "[+] Running 2/2", GREEN),
    ("", None, " ✔ Network koldemail_default    Created", CYAN),
    ("", None, " ✔ Container koldemail-openkold-1  Started", CYAN),
    ("", None, "", None),
    ("PS C:\\koldemail> ", GREEN, "", TEXT),
]
y = 60
for prompt, pc, cmd, cc in lines:
    if prompt:
        d.text((30, y), prompt, fill=pc, font=font(15))
        d.text((30 + len(prompt) * 9, y), cmd, fill=cc, font=font(15))
    else:
        d.text((30, y), cmd, fill=cc or TEXT, font=font(15))
    y += 30
save(img, "05_docker.png")

# --- Frame 6: App dashboard ---
img, d = new_frame()
browser_frame(d, "localhost:5000")
d.text((W//2, 80), "KoldEmail CRM", fill=ACCENT, font=font(36, True), anchor="mm")
# Tabs
tabs = ["Contacts", "Campaigns", "Conversations", "Forms"]
for i, tab in enumerate(tabs):
    x = 200 + i * 200
    active = i == 0
    d.rounded_rectangle([x, 130, x+160, 170], radius=6, fill=ACCENT if active else CARD)
    d.text((x+80, 150), tab, fill=(255,255,255) if active else MUTED, font=font(13), anchor="mm")
# Contacts table
d.rounded_rectangle([150, 190, W-150, 620], radius=10, fill=CARD, outline=BORDER)
d.text((180, 200), "Contacts", fill=ACCENT, font=font(18, True))
# Table header
d.text((180, 240), "Name", fill=ACCENT, font=font(13, True))
d.text((430, 240), "Phone", fill=ACCENT, font=font(13, True))
d.text((680, 240), "Email", fill=ACCENT, font=font(13, True))
d.text((930, 240), "Source", fill=ACCENT, font=font(13, True))
# Table rows
contacts = [
    ("John Smith", "+1 (555) 123-4567", "john@example.com", "form:contact"),
    ("Sarah Johnson", "+1 (555) 234-5678", "sarah@example.com", "form:quote"),
    ("Mike Davis", "+1 (555) 345-6789", "mike@example.com", "manual"),
]
for i, (name, phone, email, source) in enumerate(contacts):
    y = 275 + i * 45
    d.line([(170, y-8), (W-170, y-8)], fill=BORDER, width=1)
    d.text((180, y), name, fill=TEXT, font=font(13))
    d.text((430, y), phone, fill=MUTED, font=font(13))
    d.text((680, y), email, fill=MUTED, font=font(13))
    d.text((930, y), source, fill=MUTED, font=font(13))
save(img, "06_dashboard.png")

# --- Frame 7: Conversations ---
img, d = new_frame()
browser_frame(d, "localhost:5000")
d.text((W//2, 80), "KoldEmail CRM", fill=ACCENT, font=font(36, True), anchor="mm")
tabs = ["Contacts", "Campaigns", "Conversations", "Forms"]
for i, tab in enumerate(tabs):
    x = 200 + i * 200
    active = i == 2
    d.rounded_rectangle([x, 130, x+160, 170], radius=6, fill=ACCENT if active else CARD)
    d.text((x+80, 150), tab, fill=(255,255,255) if active else MUTED, font=font(13), anchor="mm")
# Conversation view
d.rounded_rectangle([150, 190, W-150, 620], radius=10, fill=CARD, outline=BORDER)
d.text((180, 200), "John Smith", fill=TEXT, font=font(18, True))
d.text((180, 225), "+1 (555) 123-4567", fill=MUTED, font=font(13))
# Messages
msgs = [
    ("in", "Hi, I need a quote for tree removal", 260),
    ("out", "Hey John! Thanks for reaching out. What size tree?", 330),
    ("in", "It's a large oak, maybe 40 feet", 400),
    ("out", "Got it. Can you send a photo? I'll get you a quote today.", 470),
]
for direction, text, y in msgs:
    if direction == "in":
        d.rounded_rectangle([180, y, 550, y+40], radius=10, fill=(30, 35, 50))
        d.text((195, y+20), text, fill=TEXT, font=font(12), anchor="lm")
    else:
        d.rounded_rectangle([W-550, y, W-180, y+40], radius=10, fill=ACCENT)
        d.text((W-535, y+20), text, fill=(255,255,255), font=font(12), anchor="lm")
# Reply box
d.rounded_rectangle([180, 540, W-180, 580], radius=6, fill=(13, 17, 23), outline=BORDER)
d.text((195, 560), "Type a reply...", fill=MUTED, font=font(13), anchor="lm")
save(img, "07_conversation.png")

# --- Frame 8: Outro ---
img, d = new_frame()
d.text((W//2, 250), "koldemail.com", fill=ACCENT, font=font(56, True), anchor="mm")
d.text((W//2, 330), "Free. Open source. Yours.", fill=MUTED, font=font(22), anchor="mm")
d.text((W//2, 420), "Fork it. Customize it. Deploy it.", fill=TEXT, font=font(18), anchor="mm")
save(img, "08_outro.png")

print("All frames created in", OUT)
