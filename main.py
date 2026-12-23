import os
import time
import json
import hmac
import hashlib
import requests
from fastapi import FastAPI, Request, Response, BackgroundTasks
from google import genai
from google.genai import types
from fastapi.responses import HTMLResponse

app = FastAPI()

# ==========================================
# 1. ค่า Config จาก Render Environment
# ==========================================
FB_VERIFY_TOKEN = os.environ.get("FB_VERIFY_TOKEN", "mybot_verify_2026")
FB_APP_SECRET = os.environ.get("FB_APP_SECRET", "")
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "")
SUPABASE_URL = os.environ.get("SUPABASE_URL", "").rstrip("/")
SUPABASE_KEY = os.environ.get("SUPABASE_KEY", "")

# แปลง PAGES_CONFIG (JSON string) เป็น dict: {"page_id": "page_access_token"}
try:
    PAGES_CONFIG = json.loads(os.environ.get("PAGES_CONFIG", "{}"))
except Exception:
    PAGES_CONFIG = {}

# ตั้งค่าบุคลิก/น้ำเสียงของแต่ละเพจ
PAGE_PERSONAS = {
    "default": (
        "คุณคือผู้ช่วยแอดมินขายของที่สุภาพ เป็นกันเอง พูดจาเป็นธรรมชาติ "
        "ตอบสั้นกระชับ เข้าใจง่าย ไม่ใช้คำฟุ่มเฟือยเหมือนหุ่นยนต์ "
        "มีหน้าที่แนะนำสินค้าที่ตรงกับความต้องการของลูกค้าจากข้อมูลที่ให้ไว้เท่านั้น "
        "ห้ามเดาราคาหรือโปรโมชันเองเด็ดขาด"
    )
}

ai_client = genai.Client(api_key=GEMINI_API_KEY) if GEMINI_API_KEY else None
GRAPH_API_VERSION = "v22.0"

# ลำดับโมเดลสำรอง (กัน Error 503 UNAVAILABLE)
FALLBACK_MODELS = ["gemini-2.5-flash", "gemini-2.5-flash-lite", "gemini-3.8-flash"]

# คำสั่งหรือคีย์เวิร์ดที่ทำให้บอทหยุดตอบเพื่อให้แอดมินคุยเอง
HANDOVER_KEYWORDS = [
    "คุยกับแอดมิน", "คุยกับคน", "ขอคุยกับเจ้าหน้าที่",
    "ส่งสลิป", "โอนแล้ว", "แจ้งโอน", "แนบสลิป", "投诉", "ร้องเรียน"
]

def generate_ai_reply(contents, system_instruction: str, temperature: float = 0.5) -> str:
    if not ai_client:
        return ""
    for model_name in FALLBACK_MODELS:
        try:
            resp = ai_client.models.generate_content(
                model=model_name,
                contents=contents,
                config=types.GenerateContentConfig(
                    system_instruction=system_instruction,
                    temperature=temperature,
                ),
            )
            text = (resp.text or "").strip().replace("**", "")
            if text:
                print(f"[AI] ตอบสำเร็จด้วยโมเดล: {model_name}")
                return text
        except Exception as e:
            print(f"[AI] โมเดล {model_name} ล้มเหลว: {e}")
            time.sleep(1)
    return ""

# ==========================================
# 2. ฟังก์ชันจัดการ Supabase (REST API ตรง ไม่ต้องลงไลบรารีเพิ่ม)
# ==========================================
def sb_headers():
    return {
        "apikey": SUPABASE_KEY,
        "Authorization": f"Bearer {SUPABASE_KEY}",
        "Content-Type": "application/json",
        "Prefer": "return=minimal"
    }

def is_thread_paused(page_id: str, sender_id: str) -> bool:
    if not SUPABASE_URL or not SUPABASE_KEY:
        return False
    url = f"{SUPABASE_URL}/rest/v1/chat_threads?page_id=eq.{page_id}&sender_id=eq.{sender_id}&select=status"
    try:
        r = requests.get(url, headers=sb_headers(), timeout=10)
        if r.status_code == 200 and r.json():
            return r.json()[0].get("status") == "paused"
    except Exception as e:
        print(f"Supabase check thread error: {e}")
    return False

def set_thread_status(page_id: str, sender_id: str, status: str):
    if not SUPABASE_URL or not SUPABASE_KEY:
        return
    url = f"{SUPABASE_URL}/rest/v1/chat_threads"
    headers = sb_headers()
    headers["Prefer"] = "resolution=merge-duplicates"
    payload = {"page_id": page_id, "sender_id": sender_id, "status": status}
    try:
        requests.post(url, headers=headers, json=payload, timeout=10)
    except Exception as e:
        print(f"Supabase set thread status error: {e}")

def save_chat_message(page_id: str, sender_id: str, role: str, message: str):
    if not SUPABASE_URL or not SUPABASE_KEY:
        return
    url = f"{SUPABASE_URL}/rest/v1/chat_messages"
    payload = {"page_id": page_id, "sender_id": sender_id, "role": role, "message": message}
    try:
        requests.post(url, headers=sb_headers(), json=payload, timeout=10)
    except Exception as e:
        print(f"Supabase save message error: {e}")

def get_chat_history(page_id: str, sender_id: str, limit: int = 10) -> list:
    if not SUPABASE_URL or not SUPABASE_KEY:
        return []
    url = (
        f"{SUPABASE_URL}/rest/v1/chat_messages"
        f"?page_id=eq.{page_id}&sender_id=eq.{sender_id}"
        f"&order=created_at.desc&limit={limit}"
    )
    try:
        r = requests.get(url, headers=sb_headers(), timeout=10)
        if r.status_code == 200:
            rows = r.json()
            rows.reverse()  # เรียงจากเก่า -> ใหม่
            return rows
    except Exception as e:
        print(f"Supabase get history error: {e}")
    return []

def get_products_text(page_id: str) -> str:
    if not SUPABASE_URL or not SUPABASE_KEY:
        return "ยังไม่มีข้อมูลสินค้าในระบบ"
    url = f"{SUPABASE_URL}/rest/v1/products?page_id=eq.{page_id}&is_active=eq.true&select=name,price,description,stock_status"
    try:
        r = requests.get(url, headers=sb_headers(), timeout=10)
        if r.status_code == 200:
            items = r.json()
            if not items:
                return "ยังไม่มีรายการสินค้าสำหรับเพจนี้"
            lines = []
            for p in items:
                status = "มีสินค้า" if p.get("stock_status") == "in_stock" else "สินค้าหมด"
                lines.append(f"- {p['name']} | ราคา {p['price']} บาท ({status}): {p.get('description', '')}")
            return "\n".join(lines)
    except Exception as e:
        print(f"Supabase get products error: {e}")
    return "ไม่สามารถดึงข้อมูลสินค้าได้ชั่วคราว"

# ==========================================
# 3. ฟังก์ชันส่งข้อความกลับไปที่ Facebook Messenger
# ==========================================
def send_fb_message(page_id: str, recipient_id: str, text: str):
    token = PAGES_CONFIG.get(page_id)
    if not token:
        print(f"No token found for page_id={page_id}")
        return
    url = f"https://graph.facebook.com/{GRAPH_API_VERSION}/{page_id}/messages?access_token={token}"
    payload = {
        "recipient": {"id": recipient_id},
        "message": {"text": text}
    }
    try:
        r = requests.post(url, json=payload, timeout=15)
        if r.status_code != 200:
            print(f"FB Send Error: {r.status_code} {r.text}")
    except Exception as e:
        print(f"FB Send Exception: {e}")

def notify_admin(message: str):
    token = os.getenv("LINE_CHANNEL_ACCESS_TOKEN")
    user_id = os.getenv("LINE_USER_ID")
    if not token or not user_id:
        return
    try:
        res = requests.post(
            "https://api.line.me/v2/bot/message/push",
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {token}",
            },
            json={
                "to": user_id,
                "messages": [{"type": "text", "text": message}],
            },
            timeout=10,
        )
        print(f"LINE Notify Status: {res.status_code}")
    except Exception as e:
        print(f"LINE Notify Error: {e}")

# ==========================================
# 4. ตรรกะหลักในการประมวลผลข้อความ Inbox
# ==========================================
def process_inbox_message(page_id: str, sender_id: str, user_text: str):
    if not user_text or not ai_client:
        return

    # 1) บันทึกข้อความของลูกค้าลง Supabase
    save_chat_message(page_id, sender_id, "user", user_text)
    print(f"[STEP 1] saved user message: {user_text}")

    # 2) เช็กว่าห้องนี้ถูกพักให้แอดมินคุยเองอยู่หรือไม่
    if is_thread_paused(page_id, sender_id):
        print(f"Thread {sender_id} is paused (Admin handling).")
        return

    # 3) เช็กคีย์เวิร์ดส่งต่อแอดมิน
    if any(kw in user_text for kw in HANDOVER_KEYWORDS):
        set_thread_status(page_id, sender_id, "paused")
        reply = "รับทราบครับ เดี๋ยวแอดมินตัวจริงรีบเข้ามาดูแลและตอบกลับให้นะครับ รอสักครู่น้า 🙏"
        send_fb_message(page_id, sender_id, reply)
        save_chat_message(page_id, sender_id, "model", reply)
        return

    # 4) ดึงข้อมูลสินค้า + ประวัติการคุยล่าสุด
    products_info = get_products_text(page_id)
    history = get_chat_history(page_id, sender_id, limit=10)
    persona = PAGE_PERSONAS.get(page_id, PAGE_PERSONAS["default"])

    system_instruction = f"""
{persona}

ข้อมูลสินค้า/บริการที่มีในร้านตอนนี้:
{products_info}

กติกาการตอบเพื่อปิดการขาย:
1. อ้างอิงข้อมูลสินค้าและราคาจากด้านบนเท่านั้น ห้ามแต่งราคาหรือส่วนลดเอง
2. หากลูกค้าสนใจหรือถามราคา ให้แนะนำตัวเลือกที่เหมาะกับลูกค้าและปิดท้ายด้วยคำถามเบาๆ เพื่อช่วยตัดสินใจ (เช่น ต้องการรับเป็นแพ็กเกจไหน หรืออยากให้ช่วยเช็กอะไรเพิ่มเติม)
3. หากลูกค้าถามนอกเหนือจากข้อมูลสินค้า หรือต้องการโอนเงิน/ส่งสลิป/ทดลองใช้ ให้แจ้งว่าจะส่งต่อให้แอดมินเข้ามาช่วยดูแลต่อ และให้ใส่คำว่า [HANDOVER] ไว้ท้ายสุดของข้อความ
4. ห้ามใช้เครื่องหมาย Markdown เช่น ** หรือ # ในคำตอบ
"""

    contents = []
    for row in history:
        role = "user" if row["role"] == "user" else "model"
        contents.append(types.Content(role=role, parts=[types.Part.from_text(text=row["message"])]))
    print(f"[STEP 2] calling Gemini with {len(contents)} messages...")
    try:
        reply = generate_ai_reply(contents, system_instruction, temperature=0.4)
        need_handover = "[HANDOVER]" in reply
        reply = reply.replace("[HANDOVER]", "").strip()

        print(f"[STEP 3] AI reply: {reply}")
        if reply:
            send_fb_message(page_id, sender_id, reply)
            save_chat_message(page_id, sender_id, "model", reply)

        if need_handover:
            set_thread_status(page_id, sender_id, "paused")
            notify_admin(
                f"🔔 ลูกค้าขอคุยแอดมิน / ปิดการขาย!\n"
                f"💬 ข้อความล่าสุด: {user_text}\n"
                f"👤 Sender ID: {sender_id}\n"
                f"👉 เปิดแชต: https://business.facebook.com/latest/inbox/all"
            )
    except Exception as e:
        print(f"Gemini Inbox Error: {e}")

# ==========================================
# 4.5 ตรรกะหลักในการประมวลผลและตอบคอมเมนต์ (Feed)
# ==========================================
def get_post_caption(post_id: str, token: str) -> str:
    if not post_id or not token:
        return ""
    url = f"https://graph.facebook.com/{GRAPH_API_VERSION}/{post_id}?fields=message&access_token={token}"
    try:
        r = requests.get(url, timeout=10)
        if r.status_code == 200:
            return r.json().get("message", "")
    except Exception as e:
        print(f"[COMMENT] Get post caption error: {e}")
    return ""

def process_comment_event(page_id: str, value: dict):
    if value.get("item") != "comment" or value.get("verb") != "add":
        return

    comment_id = value.get("comment_id")
    post_id = value.get("post_id")
    sender = value.get("from", {})
    sender_id = sender.get("id")
    sender_name = sender.get("name", "ลูกค้า")
    comment_text = (value.get("message") or "").strip()

    # ข้ามถ้าเป็นคอมเมนต์ของเพจเอง หรือไม่มีข้อความ
    if not comment_id or not comment_text or sender_id == page_id:
        return

    token = PAGES_CONFIG.get(page_id)
    if not token:
        print(f"[COMMENT] ไม่พบ Token ใน PAGES_CONFIG สำหรับ page_id={page_id}")
        return

    if not ai_client:
        print("[COMMENT] ไม่พบ GEMINI_API_KEY")
        return

    print(f"[COMMENT] ได้รับคอมเมนต์จาก {sender_name} (page={page_id}): {comment_text}")

    # ดึงแคปชันโพสต์มาให้ AI อ่านบริบท
    post_caption = get_post_caption(post_id, token)

    system_instruction = (
        "คุณคือแอดมินเพจ Facebook ที่สุภาพ เป็นกันเอง พูดจาเป็นธรรมชาติเหมือนคนจริง "
        "ตอบคอมเมนต์สั้นกระชับ 1-2 ประโยค ตรงบริบทโพสต์และคอมเมนต์ "
        "ห้ามใช้ Markdown เช่น ** หรือ #"
    )
    prompt = f"เนื้อหาโพสต์: {post_caption or '(ไม่มีข้อความ)'}\nคอมเมนต์จาก {sender_name}: {comment_text}\n\nกรุณาตอบกลับคอมเมนต์นี้:"

    try:
        reply = generate_ai_reply(prompt, system_instruction, temperature=0.5)
        if not reply:
            print("[COMMENT] AI ไม่สามารถสร้างคำตอบได้ (ทุกโมเดลล้มเหลว)")
            return

        # 1) กดถูกใจคอมเมนต์
        requests.post(
            f"https://graph.facebook.com/{GRAPH_API_VERSION}/{comment_id}/likes",
            params={"access_token": token},
            timeout=10,
        )

        # 2) ตอบกลับคอมเมนต์
        r = requests.post(
            f"https://graph.facebook.com/{GRAPH_API_VERSION}/{comment_id}/comments",
            params={"access_token": token},
            json={"message": reply},
            timeout=15,
        )
        if r.status_code == 200:
            print(f"[COMMENT] ตอบกลับสำเร็จ: {reply}")
        else:
            print(f"[COMMENT] ตอบกลับไม่สำเร็จ: {r.status_code} {r.text}")

    except Exception as e:
        print(f"[COMMENT] Gemini/Reply Error: {e}")

# ====================================
# 5. Webhook Endpoints
# ====================================
@app.api_route("/", methods=["GET", "HEAD"])
def health_check():
    return {"status": "ok", "service": "Smart AutoChat (Comment + Inbox)"}

@app.get("/webhook")
def verify_webhook(request: Request):
    params = request.query_params
    mode = params.get("hub.mode")
    token = params.get("hub.verify_token")
    challenge = params.get("hub.challenge")
    if mode == "subscribe" and token == FB_VERIFY_TOKEN:
        return Response(content=challenge, media_type="text/plain")
    return Response(content="Forbidden", status_code=403)

@app.post("/webhook")
async def receive_webhook(request: Request, background_tasks: BackgroundTasks):
    body = await request.body()

    # ตรวจสอบลายเซ็น Webhook (ถ้าตั้ง FB_APP_SECRET ไว้)
    if FB_APP_SECRET:
        sig_header = request.headers.get("X-Hub-Signature-256", "")
        expected = "sha256=" + hmac.new(FB_APP_SECRET.encode(), body, hashlib.sha256).hexdigest()
        if not hmac.compare_digest(sig_header, expected):
            return Response(content="Invalid signature", status_code=403)

    data = json.loads(body.decode("utf-8"))
    if data.get("object") == "page":
        for entry in data.get("entry", []):
            page_id = entry.get("id")

            # --- ส่วนที่ 1: จัดการข้อความ Inbox (Messenger) ---
            for event in entry.get("messaging", []):
                sender_id = event.get("sender", {}).get("id")
                message = event.get("message", {})

                # ดักข้อความฝั่งเพจ (message_echoes)
                if message.get("is_echo"):
                    # ถ้ามี app_id แปลว่าบอทเป็นคนส่งเอง -> ข้ามไปเลย
                    if message.get("app_id"):
                        continue

                    customer_id = event.get("recipient", {}).get("id")
                    admin_text = (message.get("text") or "").strip()

                    if not customer_id:
                        continue

                    # 1) ถ้าแอดมินพิมพ์ประโยคปิดท้ายสุภาพ (หรือ /bot) -> ปลุกบอทกลับมาทำงาน
                    resume_triggers = ["ยินดีให้บริการครับ 🙏", "ขอบคุณที่ใช้บริการครับ 🙏", "/bot"]
                    if any(t in admin_text for t in resume_triggers):
                        set_thread_status(page_id, customer_id, "active")
                        notify_admin(f"✅ ปลุกบอทกลับมาทำงานแล้ว!\n👤 ลูกค้า ID: {customer_id}")
                        print(f"[ADMIN CMD] Resumed bot for {customer_id}")

                    # 2) ถ้าแอดมินพิมพ์ข้อความอื่นๆ เอง -> สั่งพักบอทหลีกทางอัตโนมัติ (แจ้งเตือนแค่ครั้งแรก)
                    else:
                        if not is_thread_paused(page_id, customer_id):
                            set_thread_status(page_id, customer_id, "paused")
                            notify_admin(f"⏸️ แอดมินเข้าตอบเอง บอทหลีกทางให้แล้ว\n👤 ลูกค้า ID: {customer_id}")
                            print(f"[ADMIN AUTO-PAUSE] Paused bot for {customer_id}")
                    continue

                if not sender_id or sender_id == page_id:
                    continue

                if "text" in message:
                    user_text = message["text"].strip()
                    background_tasks.add_task(process_inbox_message, page_id, sender_id, user_text)
                elif "attachments" in message:
                    # กรณีลูกค้าส่งรูป/สลิป -> หยุดบอทให้แอดมินเช็ก
                    background_tasks.add_task(
                        process_inbox_message, page_id, sender_id, "ส่งสลิป/รูปภาพแนบมา"
                    )

            # --- ส่วนที่ 2: จัดการคอมเมนต์ (feed) ---
            for change in entry.get("changes", []):
                if change.get("field") == "feed":
                    value = change.get("value", {})
                    background_tasks.add_task(process_comment_event, page_id, value)

    return {"status": "received"}

@app.get("/privacy", response_class=HTMLResponse)
async def privacy_policy():
    return """
    <!DOCTYPE html>
    <html lang="th">
    <head>
        <meta charset="UTF-8">
        <meta name="viewport" content="width=device-width, initial-scale=1.0">
        <title>Privacy Policy - Smart AutoChat</title>
        <style>body{font-family:sans-serif;max-width:720px;margin:40px auto;padding:0 20px;line-height:1.7;color:#222;}</style>
    </head>
    <body>
        <h1>Privacy Policy (นโยบายความเป็นส่วนตัว) - Smart AutoChat</h1>
        <p><strong>Effective Date:</strong> December 2026</p>
        <p>Smart AutoChat provides an AI-powered automated customer support assistant for Facebook Pages.</p>
        <h2>1. Information We Collect</h2>
        <p>When you interact with a connected Facebook Page via Messenger or post comments, we process your Page-Scoped User ID (PSID) and message/comment text solely to generate relevant automated replies.</p>
        <h2>2. How We Use Information</h2>
        <ul>
            <li>To respond automatically to customer inquiries on Messenger and Page comments.</li>
            <li>To maintain conversation context and hand over conversations to human Page admins when requested.</li>
        </ul>
        <p>We do not sell, rent, or share user data with third parties for marketing purposes.</p>
        <h2>3. Data Retention & Deletion</h2>
        <p>Conversation logs are stored securely only as long as needed to provide the service. Users may request deletion of their data at any time via our <a href="/data-deletion">Data Deletion page</a>.</p>
        <h2>4. Contact Us</h2>
        <p>For privacy questions, please contact us via Facebook Page: <strong>Smart AutoChat</strong> or email: <strong>your-email@gmail.com</strong></p>
    </body>
    </html>
    """

@app.get("/data-deletion", response_class=HTMLResponse)
async def data_deletion():
    return """
    <!DOCTYPE html>
    <html lang="th">
    <head>
        <meta charset="UTF-8">
        <meta name="viewport" content="width=device-width, initial-scale=1.0">
        <title>User Data Deletion - Smart AutoChat</title>
        <style>body{font-family:sans-serif;max-width:720px;margin:40px auto;padding:0 20px;line-height:1.7;color:#222;}</style>
    </head>
    <body>
        <h1>User Data Deletion Instructions (วิธีขอลบข้อมูลผู้ใช้)</h1>
        <p>If you wish to delete your conversation data collected by <strong>Smart AutoChat</strong>, please follow one of these methods:</p>
        <ol>
            <li>Send a direct message saying <strong>"ขอลบข้อมูล / Delete my data"</strong> to our Facebook Page (<strong>Smart AutoChat</strong>).</li>
            <li>Or email us at <strong>your-email@gmail.com</strong> with your Facebook name or Page-Scoped ID.</li>
        </ol>
        <p>We will permanently delete all associated chat logs and thread records from our database within 7 business days.</p>
    </body>
    </html>
    """
