import os
import re
import json
import time
import random
import asyncio
import requests
import hmac
import hashlib
from fastapi import FastAPI, Request, Response, BackgroundTasks, HTTPException, Header

# ดึงค่า App Secret จาก Environment Variable บน Render
FB_APP_SECRET = os.getenv("FB_APP_SECRET", "")
from collections import deque
from google import genai
from google.genai import types

app = FastAPI()

# ดึงค่า Environment Variables จาก Render
VERIFY_TOKEN = os.getenv("FB_VERIFY_TOKEN", "mybot_verify_2026")
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY")

# โหลด PAGES_CONFIG ในรูปแบบ JSON: {"page_id": "page_access_token", ...}
try:
    PAGES_CONFIG = json.loads(os.getenv("PAGES_CONFIG", "{}"))
    print(f"✅ โหลดการตั้งค่าเพจสำเร็จ จำนวน {len(PAGES_CONFIG)} เพจ: {list(PAGES_CONFIG.keys())}")
except json.JSONDecodeError:
    print("❌ Error: รูปแบบ JSON ใน PAGES_CONFIG ไม่ถูกต้อง")
    PAGES_CONFIG = {}

# ตั้งค่า Gemini Client
client = genai.Client(api_key=GEMINI_API_KEY) if GEMINI_API_KEY else None

# ระบบจำกัดจำนวนการตอบต่อชั่วโมง (ป้องกันโพสต์ไวรัลแล้วบอทตอบรัวเกินไป)
MAX_REPLIES_PER_HOUR = 6
MAX_REPLIES_PER_USER_PER_HOUR = 2  # ป้องกันคนเดิมพิมพ์ปั่นหรือบอทชนบอท
reply_timestamps = {}       # เก็บประวัติเวลาที่ตอบของแต่ละเพจ
user_reply_timestamps = {}  # เก็บประวัติเวลาที่ตอบรายบุคคล: {(page_id, sender_id): deque()}

# รายการคำหยาบคาย คำสบถ และคำไม่สุภาพ (ด่านที่ 1: บล็อกทันทีโดยไม่ต้องรอ AI)
PROFANITY_WORDS = [
    "มึง", "กู", "เหี้ย", "เชี่ย", "สัส", "สัด", "ควย", "หี", "เย็ด",
    "อีดอก", "ดอกทอง", "ตอแหล", "ส้นตีน", "ชิบหาย", "ฉิบหาย",
    "ปัญญาอ่อน", "สถุล", "ระยำ", "จัญไร", "ไอ้เวร", "อีเวร", "ไอ้ควาย",
    "อีควาย", "ไอ้โง่", "อีโง่", "หน้าด้าน", "สันดาน", "ขยะสังคม",
    "fuck", "shit", "bitch", "asshole", "bastard"
]

# กำหนดบุคลิกและกฎเหล็กให้ตอบเหมือนคนไทยพิมพ์คุยจริงๆ
ANTI_BOT_RULES = (
    "กฎเหล็กในการตอบ:\n"
    "1. พิมพ์ตอบสั้นๆ แค่ 1 ประโยค (ไม่เกิน 12-18 คำ) ให้ตรงประเด็นกับทั้งเนื้อหาโพสต์และสิ่งที่ลูกเพจคอมเมนต์\n"
    "2. ห้ามทักทายชื่อคนคอมเมนต์ (ห้ามขึ้นต้นด้วย 'สวัสดีครับคุณ...')\n"
    "3. ห้ามใช้ภาษาทางการแบบคอลเซ็นเตอร์หรือ AI (ห้ามใช้คำว่า 'ยินดีเป็นอย่างยิ่ง', 'ขอขอบพระคุณ', 'สามารถสอบถามเพิ่มเติมได้')\n"
    "4. ใช้อีโมจิได้ไม่เกิน 1 ตัว หรือไม่ต้องใส่เลยก็ได้ในบางครั้ง เพื่อให้ดูไม่ซ้ำซาก\n"
    "5. หากลูกเพจถามคำถาม ให้ตอบให้ตรงคำถามโดยอ้างอิงจากเนื้อหาโพสต์เป็นหลัก หากไม่มีข้อมูลในโพสต์ให้ตอบแบบเป็นกันเองโดยไม่เดามั่ว\n"
    "6. หากคอมเมนต์มีคำหยาบคาย คำสบถ คำสรรพนามไม่สุภาพ (เช่น มึง/กู) คำด่าทอ (แม้จะพิมพ์เลี่ยงตัวสะกด) ทะเลาะวิวาท ดราม่า การเมือง ศาสนา เรื่องอ่อนไหว จับผิดว่าเป็นบอท/AI สแปมโฆษณา หรือพิมพ์มั่วไม่มีความหมาย ให้ตอบกลับมาแค่คำว่า '[SKIP]' เท่านั้น ห้ามแสดงความคิดเห็นใดๆ"
)

PAGE_PERSONAS = {
    "1427512030449790": (
        "คุณคือแอดมินเพจ 'เล่าข่าวเช้านี้' เป็นคนอัปเดตข่าวสาร กีฬา และสารคดี คุยกับลูกเพจแบบพี่น้องเป็นกันเอง "
        "ใช้คำลงท้าย 'ครับ' แบบสบายๆ ตอบรับตรงประเด็นกับเรื่องที่ลูกเพจคุย\n" + ANTI_BOT_RULES
    ),
    "1259689820560633": (
        "คุณคือแอดมินเพจ 'ของมันต้องมี - ชี้เป้าไอเทมฮิต' เป็นสายรีวิวของใช้ คุยกับลูกเพจแบบเพื่อนป้ายยาเพื่อน "
        "ใช้คำลงท้าย 'ค่า' หรือ 'เลยจ้า' แบบน่ารัก สดใส ไม่ยัดเยียดขายของ\n" + ANTI_BOT_RULES
    ),
    "1413995995199073": (
        "คุณคือแอดมินเพจ 'สารคดีสัตว์โลกสุดแปลกและธรรมชาติ' เป็นคนรักธรรมชาติและสัตว์โลก ชอบเล่าเกร็ดความรู้สนุกๆ "
        "คุยกับลูกเพจแบบสุภาพ เป็นกันเอง ใช้คำลงท้าย 'ครับ' ตอบรับตรงกับเนื้อหาคลิปหรือสารคดีที่ลูกเพจคอมเมนต์\n" + ANTI_BOT_RULES
    )
}

DEFAULT_PERSONA = (
    "คุณคือแอดมินเพจ Facebook ตอบคอมเมนต์ลูกเพจแบบคนกันเอง สั้นๆ ตรงประเด็น\n" + ANTI_BOT_RULES
)

def contains_profanity(text: str) -> bool:
    """ตรวจสอบคำหยาบคาย คำสบถ และคำไม่สุภาพเบื้องต้น"""
    lowered = text.lower().replace(" ", "")
    for word in PROFANITY_WORDS:
        if word in lowered:
            return True
    return False

def is_meaningless_comment(text: str) -> bool:
    """กรองคอมเมนต์ขยะเบื้องต้น เช่น สัญลักษณ์ล้วน ตัวเลขล้วน หรือการกดแป้นมั่วๆ"""
    cleaned = text.strip()
    if not cleaned:
        return True
    if not re.search(r'[ก-๙a-zA-Z]', cleaned):
        return True
    no_space = re.sub(r'\s+', '', cleaned)
    if len(set(no_space)) == 1 and len(no_space) > 1:
        return True
    return False

def can_reply_now(page_id: str, sender_id: str) -> tuple[bool, str]:
    """ตรวจสอบโควตาทั้งภาพรวมของเพจ และโควตารายบุคคลต่อชั่วโมง"""
    now = time.time()

    if page_id not in reply_timestamps:
        reply_timestamps[page_id] = deque()
    while reply_timestamps[page_id] and now - reply_timestamps[page_id][0] > 3600:
        reply_timestamps[page_id].popleft()

    if len(reply_timestamps[page_id]) >= MAX_REPLIES_PER_HOUR:
        return False, f"เกินโควตาเพจ ({MAX_REPLIES_PER_HOUR} ครั้ง/ชม.)"

    if sender_id:
        user_key = (page_id, sender_id)
        if user_key not in user_reply_timestamps:
            user_reply_timestamps[user_key] = deque()
        while user_reply_timestamps[user_key] and now - user_reply_timestamps[user_key][0] > 3600:
            user_reply_timestamps[user_key].popleft()

        if len(user_reply_timestamps[user_key]) >= MAX_REPLIES_PER_USER_PER_HOUR:
            return False, f"เกินโควตารายบุคคล ({MAX_REPLIES_PER_USER_PER_HOUR} ครั้ง/ชม. สำหรับผู้ใช้ {sender_id})"

    return True, ""

def record_reply(page_id: str, sender_id: str):
    """บันทึกเวลาที่ตอบสำเร็จทั้งระดับเพจและรายบุคคล"""
    now = time.time()
    if page_id not in reply_timestamps:
        reply_timestamps[page_id] = deque()
    reply_timestamps[page_id].append(now)

    if sender_id:
        user_key = (page_id, sender_id)
        if user_key not in user_reply_timestamps:
            user_reply_timestamps[user_key] = deque()
        user_reply_timestamps[user_key].append(now)

def has_page_already_replied(comment_id: str, page_id: str, page_access_token: str) -> bool:
    """ตรวจสอบว่าแอดมินได้เข้าไปตอบกลับคอมเมนต์นี้ด้วยตัวเองไปก่อนหน้าแล้วหรือไม่"""
    url = f"https://graph.facebook.com/v27.0/{comment_id}/comments"
    params = {
        "fields": "from",
        "limit": 10,
        "access_token": page_access_token
    }
    try:
        res = requests.get(url, params=params, timeout=8)
        if res.status_code == 200:
            replies = res.json().get("data", [])
            for rep in replies:
                rep_from_id = str(rep.get("from", {}).get("id", ""))
                if rep_from_id == page_id or rep_from_id in PAGES_CONFIG:
                    return True
    except Exception as e:
        print(f"⚠️ เช็กคอมเมนต์ย่อยของ {comment_id} ไม่สำเร็จ: {e}")
    return False

def fetch_post_context(target_id: str, page_access_token: str) -> str:
    """ดึงข้อความของโพสต์หรือคลิป Reels ต้นทางเพื่อให้ AI ตอบคอมเมนต์ได้ตรงบริบท"""
    if not target_id:
        return ""
    url = f"https://graph.facebook.com/v27.0/{target_id}"
    # ใช้เฉพาะ message, story, description (ไม่มี title แล้ว)
    params = {
        "fields": "message,story,description",
        "access_token": page_access_token,  # แก้จาก page_token เป็น page_access_token
    }
    try:
        res = requests.get(url, params=params, timeout=8)
        if res.status_code == 200:
            data = res.json()
            post_text = (
                data.get("message")
                or data.get("description")
                or data.get("story")
                or ""
            )
            return post_text.strip()[:600]
        else:
            print(f"⚠️ ดึงเนื้อหา {target_id} ไม่สำเร็จ ({res.status_code}): {res.text}", flush=True)
    except Exception as e:
        print(f"⚠️ ดึงเนื้อหาโพสต์/Reels {target_id} ไม่สำเร็จ: {e}", flush=True)
    return ""

def generate_ai_reply(page_id: str, comment_text: str, post_context: str = "") -> str:
    """สร้างข้อความตอบกลับด้วย Gemini AI (คืนค่า '[SKIP]' หากพบคำหยาบ/ดราม่า/ไม่มีความหมาย หรือเมื่อ API ขัดข้อง)"""
    if not client:
        return "[SKIP]"

    system_instruction = PAGE_PERSONAS.get(page_id, DEFAULT_PERSONA)
    
    if post_context:
        prompt = (
            f"เนื้อหาโพสต์/คลิปของเพจ: \"{post_context}\"\n"
            f"ลูกเพจคอมเมนต์ใต้โพสต์นี้ว่า: \"{comment_text}\"\n"
            f"วิเคราะห์คอมเมนต์ หากมีคำหยาบคาย คำสบถ ภาษาไม่สุภาพ ดราม่า เรื่องอ่อนไหว จับผิดว่าเป็นบอท/AI สแปม หรือพิมพ์มั่วไม่มีความหมายให้ตอบ '[SKIP]' หากสุภาพและปกติให้พิมพ์ตอบกลับสั้นๆ 1 ประโยค:"
        )
    else:
        prompt = (
            f"ลูกเพจคอมเมนต์ว่า: \"{comment_text}\"\n"
            f"วิเคราะห์คอมเมนต์ หากมีคำหยาบคาย คำสบถ ภาษาไม่สุภาพ ดราม่า เรื่องอ่อนไหว จับผิดว่าเป็นบอท/AI สแปม หรือพิมพ์มั่วไม่มีความหมายให้ตอบ '[SKIP]' หากสุภาพและปกติให้พิมพ์ตอบกลับสั้นๆ 1 ประโยค:"
        )

    for model_name in ["gemini-3.8-flash", "gemini-3.5-flash"]:
        try:
            response = client.models.generate_content(
                model=model_name,
                contents=prompt,
                config=types.GenerateContentConfig(
                    system_instruction=system_instruction,
                    temperature=0.85,
                    max_output_tokens=300,
                    thinking_config=types.ThinkingConfig(thinking_budget=0),
                ),
            )
            reply = response.text.strip().strip('"').strip("'")
            if reply:
                return reply
        except Exception as e:
            print(f"Gemini API Error ({model_name}): {e}")
            continue

    return "[SKIP]"

def like_comment(comment_id: str, page_access_token: str):
    """กดถูกใจ (Like) คอมเมนต์"""
    url = f"https://graph.facebook.com/v27.0/{comment_id}/likes"
    try:
        res = requests.post(url, data={"access_token": page_access_token}, timeout=10)
        if res.status_code == 200:
            print(f"👍 กดถูกใจคอมเมนต์ {comment_id} เรียบร้อย")
        else:
            print(f"⚠️ กดถูกใจไม่สำเร็จ ({res.status_code}): {res.text}")
    except Exception as e:
        print(f"❌ Like Error: {e}")

def reply_to_comment(comment_id: str, message: str, page_access_token: str) -> bool:
    """ส่งข้อความตอบกลับคอมเมนต์ผ่าน Facebook Graph API"""
    url = f"https://graph.facebook.com/v27.0/{comment_id}/comments"
    payload = {
        "message": message,
        "access_token": page_access_token
    }
    try:
        res = requests.post(url, data=payload, timeout=10)
        if res.status_code == 200:
            print(f"✅ ตอบคอมเมนต์ {comment_id} สำเร็จ: {message}")
            return True
        else:
            print(f"❌ ตอบคอมเมนต์ไม่สำเร็จ ({res.status_code}): {res.text}")
            return False
    except Exception as e:
        print(f"❌ Request Error: {e}")
        return False

async def process_human_like_reply(page_id: str, target_id: str, comment_id: str, message: str, sender_id: str, sender_name: str, page_token: str):
    """จำลองพฤติกรรมแอดมินคนจริง: รอเวลา + เช็กแอดมินตอบเอง + กรองดราม่า/ขยะ + กดไลก์ + กันปั่นรายบุคคล"""
    try:
        delay = random.randint(60, 210)
        print(f"⏳ [เพจ {page_id}] รอ {delay} วินาที ก่อนจัดการคอมเมนต์ของ {sender_name}...", flush=True)
        await asyncio.sleep(delay)

        if has_page_already_replied(comment_id, page_id, page_token):
            print(f"🙋‍♂️ แอดมินตอบคอมเมนต์ {comment_id} ไปแล้ว บอทยกเลิกการตอบซ้ำ", flush=True)
            return

        post_context = fetch_post_context(target_id, page_token)
        ai_reply = generate_ai_reply(page_id, message, post_context)

        if "[SKIP]" in ai_reply.upper():
            print(f"🚫 ตรวจพบคอมเมนต์ไม่สุภาพ/ดราม่า/ไม่มีความหมาย ({comment_id}) -> บอทข้ามการกดไลก์และตอบกลับทันที", flush=True)
            return

        allowed, reason = can_reply_now(page_id, sender_id)
        if not allowed:
            print(f"🛡️ {reason} -> เปลี่ยนเป็นกด Like แทนเพื่อความปลอดภัย", flush=True)
            like_comment(comment_id, page_token)
            return

        if random.random() < 0.15:
            print(f"🎲 สุ่มเลือกกด Like อย่างเดียวสำหรับคอมเมนต์นี้ (เพื่อความเป็นธรรมชาติ)", flush=True)
            like_comment(comment_id, page_token)
            return

        like_comment(comment_id, page_token)
        await asyncio.sleep(random.randint(3, 8))

        if reply_to_comment(comment_id, ai_reply, page_token):
            record_reply(page_id, sender_id)
    except Exception as e:
        print(f"🔥 เกิด Error ใน process_human_like_reply ({comment_id}): {e}", flush=True)

@app.get("/")
async def health_check():
    """Endpoint สำหรับเช็กสถานะเซิร์ฟเวอร์บน Render"""
    return {
        "status": "running",
        "configured_pages": list(PAGES_CONFIG.keys())
    }

@app.get("/webhook")
async def verify_webhook(request: Request):
    """ยืนยัน Webhook กับ Meta for Developers"""
    params = request.query_params
    mode = params.get("hub.mode")
    token = params.get("hub.verify_token")
    challenge = params.get("hub.challenge")

    if mode == "subscribe" and token == VERIFY_TOKEN:
        print("✅ Webhook Verified Successfully!")
        return Response(content=challenge, media_type="text/plain")
    
    return Response(content="Verification failed", status_code=403)

def verify_webhook_signature(payload: bytes, signature_header: str) -> bool:
    """ตรวจสอบว่าข้อมูลมาจาก Meta (Facebook) จริงๆ หรือไม่"""
    if not FB_APP_SECRET:
        # ถ้ายังไม่ได้ตั้งค่า FB_APP_SECRET บน Render ให้ข้ามการตรวจไปก่อน (กันบอทพัง)
        print("⚠️ คำเตือน: ยังไม่ได้ตั้งค่า FB_APP_SECRET บน Render")
        return True

    if not signature_header or not signature_header.startswith("sha256="):
        return False

    expected_signature = "sha256=" + hmac.new(
        FB_APP_SECRET.encode("utf-8"),
        payload,
        hashlib.sha256
    ).hexdigest()

    # ใช้ compare_digest เพื่อป้องกัน Timing Attack
    return hmac.compare_digest(expected_signature, signature_header)

@app.post("/webhook")
async def handle_webhook(request: Request, background_tasks: BackgroundTasks):
    """รับเหตุการณ์คอมเมนต์จาก Facebook (รองรับทั้งโพสต์ปกติและ Reels) และแสดง log ชัดเจน"""
    # 1. อ่านข้อมูลดิบ (Raw bytes) และลายเซ็นจาก Meta
    raw_body = await request.body()
    signature = request.headers.get("X-Hub-Signature-256", "")

    # 2. ตรวจสอบลายเซ็น X-Hub-Signature-256
    if not verify_webhook_signature(raw_body, signature):
        print("🚨 พบคำขอปลอม! ลายเซ็น X-Hub-Signature-256 ไม่ถูกต้อง")
        raise HTTPException(status_code=403, detail="Invalid signature")

    # 3. ถอดรหัส JSON เพื่อทำงานตามปกติ
    try:
        body = await request.json()
    except Exception:
        return Response(content="Invalid JSON", status_code=400)

    if body.get("object") == "page":
        for entry in body.get("entry", []):
            page_id = str(entry.get("id", ""))
            page_token = PAGES_CONFIG.get(page_id)

            # แจ้งเตือนใน Logs ทันทีหากเลข Page ID ที่ส่งมาไม่ตรงกับใน PAGES_CONFIG
            if not page_token:
                print(f"⚠️ ได้รับ Webhook จากเพจ ID: {page_id} แต่ไม่พบใน PAGES_CONFIG (เพจที่ตั้งค่าไว้: {list(PAGES_CONFIG.keys())})")
                continue

            for change in entry.get("changes", []):
                field = change.get("field")
                value = change.get("value", {})
                item = value.get("item")
                verb = value.get("verb")

                print(f"🔔 Webhook [เพจ {page_id}] field={field} | item={item} | verb={verb}")

                if field == "feed" and item == "comment" and verb == "add":
                    # รองรับทั้ง post_id (โพสต์ปกติ) และ video_id (คลิป Reels)
                    target_id = value.get("post_id") or value.get("video_id") or ""
                    comment_id = value.get("comment_id")
                    message = value.get("message", "").strip()
                    sender_info = value.get("from", {})
                    sender_id = str(sender_info.get("id", ""))
                    sender_name = sender_info.get("name", "ลูกเพจ")

                    if sender_id == page_id or sender_id in PAGES_CONFIG:
                        print(f"⏭️ ข้ามคอมเมนต์จากเพจตัวเอง ({sender_name})")
                        continue

                    if not message or not comment_id:
                        print(f"⚠️ ข้ามเนื่องจากไม่มีข้อความหรือไม่มี comment_id (value={value})")
                        continue

                    if contains_profanity(message):
                        print(f"🤬 ข้ามคอมเมนต์หยาบคาย/ไม่สุภาพจาก {sender_name}: {message}")
                        continue

                    if is_meaningless_comment(message):
                        print(f"⏭️ ข้ามคอมเมนต์ไม่มีความหมายจาก {sender_name}: {message}")
                        continue

                    print(f"📩 คอมเมนต์ใหม่จากเพจ {page_id} โดย {sender_name}: {message}")
                    background_tasks.add_task(
                        process_human_like_reply,
                        page_id,
                        target_id,
                        comment_id,
                        message,
                        sender_id,
                        sender_name,
                        page_token
                    )

    return {"status": "ok"}
