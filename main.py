from fastapi import FastAPI, HTTPException, Request, Depends
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from fastapi.middleware.cors import CORSMiddleware
from dotenv import load_dotenv
from supabase import create_client
from twilio.rest import Client
from datetime import datetime, date, timedelta
from apscheduler.schedulers.background import BackgroundScheduler
from pydantic import BaseModel
import os
import httpx
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse


load_dotenv()
app = FastAPI()
@app.get("/app")
def serve_frontend():
    # File ka absolute path
    html_path = os.path.join(os.path.dirname(__file__), "index.html")
    if not os.path.exists(html_path):
        return {"error": f"File not found at {html_path}"}
    return FileResponse(html_path)

# CORS — frontend se API call allow karne ke liye
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

supabase = create_client(
    os.getenv("SUPABASE_URL"),
    os.getenv("SUPABASE_KEY")
)

twilio_sid = os.getenv("TWILIO_ACCOUNT_SID")
twilio_token = os.getenv("TWILIO_AUTH_TOKEN")
twilio_client = Client(twilio_sid, twilio_token) if twilio_sid and twilio_token else None

security = HTTPBearer()

# ── Auth Helper ──────────────────────────────────────
async def get_current_user(credentials: HTTPAuthorizationCredentials = Depends(security)):
    token = credentials.credentials
    try:
        user = supabase.auth.get_user(token)
        if not user or not user.user:
            raise HTTPException(status_code=401, detail="Invalid token")
        return user.user
    except Exception:
        raise HTTPException(status_code=401, detail="Unauthorized")

# ── Public Routes ────────────────────────────────────
@app.get("/")
def root():
    return {"status": "Carelink API is running!"}

@app.post("/missed-call-checkin")
async def missed_call_checkin(request: Request):
    try:
        form = await request.form()
        caller_number = form.get("CallFrom") or form.get("From")
        if not caller_number:
            raise HTTPException(status_code=400, detail="No caller number")

        print(f"Caller number received: {caller_number}")
        result = supabase.table("parents").select("*").eq("phone", caller_number).execute()
        print(f"Supabase result: {result.data}")

        if not result.data:
            return {"status": "unknown caller", "phone": caller_number}

        parent_id = result.data[0]["id"]
        parent_name = result.data[0]["name"]

        supabase.table("checkins").insert({
            "parent_id": parent_id,
            "method": "missed_call",
            "status": "completed"
        }).execute()

        return {"status": "checkin logged", "parent": parent_name, "method": "missed_call"}

    except Exception as e:
        print(f"Error: {e}")
        raise HTTPException(status_code=400, detail=str(e))


@app.post("/whatsapp-reply")
async def whatsapp_reply(request: Request):
    try:
        form = await request.form()
        from_number = form.get("From")  # whatsapp:+91XXXXXXXXXX
        body = form.get("Body", "").strip().lower()

        print(f"WhatsApp reply from: {from_number}, body: {body}")

        if not from_number:
            raise HTTPException(status_code=400, detail="Missing From number")

        # Number clean karo
        phone = from_number.replace("whatsapp:", "")

        # Parent dhundho
        result = supabase.table("parents").select("*").eq("phone", phone).execute()

        if not result.data:
            return {"status": "unknown"}

        parent = result.data[0]
        parent_id = parent["id"]
        parent_name = parent["name"]

        # Checkin log karo
        supabase.table("checkins").insert({
            "parent_id": parent_id,
            "method": "whatsapp",
            "status": "completed"
        }).execute()

        print(f"WhatsApp checkin logged for {parent_name}")

        # Confirmation bhejo
        if twilio_client:
            twilio_client.messages.create(
                body=f"CareLink: Check-in confirmed! {parent_name} ki family ko notify kar diya gaya.",
                from_=f"whatsapp:{os.getenv('TWILIO_WHATSAPP_FROM', '+14155238886')}",
                to=from_number
            )

        return {"status": "checkin logged"}

    except Exception as e:
        print(f"WhatsApp reply error: {e}")
        raise HTTPException(status_code=400, detail=str(e))

@app.post("/test-escalation")
def test_escalation():
    check_missed_checkins()
    return {"status": "escalation check triggered"}

# ── Protected Routes ─────────────────────────────────
class ParentsRegister(BaseModel):
    name: str
    phone: str
    city: str
    has_smartphone: bool
    preferred_checkin_time: str = "09:00"

@app.post("/register-parents")
def register_parent(data: ParentsRegister, user=Depends(get_current_user)):
    try:
        response = supabase.table("parents").insert({
            "user_id": user.id,
            "name": data.name,
            "phone": data.phone,
            "city": data.city,
            "has_smartphone": data.has_smartphone,
            "preferred_checkin_time": data.preferred_checkin_time,
        }).execute()
        return {"success": True, "data": response.data}
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))

@app.get("/my-parents")
def get_my_parents(user=Depends(get_current_user)):
    result = supabase.table("parents").select("*").eq("user_id", user.id).execute()
    return {"parents": result.data}

@app.get("/dashboard/{parent_id}")
def get_dashboard(parent_id: str, user=Depends(get_current_user)):
    today = date.today().isoformat()

    parent = supabase.table("parents").select("*").eq("id", parent_id).eq("user_id", user.id).execute()
    if not parent.data:
        raise HTTPException(status_code=404, detail="Parent not found")

    p = parent.data[0]

    today_checkin = (
        supabase.table("checkins")
        .select("*")
        .eq("parent_id", parent_id)
        .eq("status", "completed")
        .gte("timestamp", f"{today}T00:00:00")
        .execute()
    )

    week = []
    for i in range(6, -1, -1):
        d = (date.today() - timedelta(days=i)).isoformat()
        checkin = (
            supabase.table("checkins")
            .select("*")
            .eq("parent_id", parent_id)
            .eq("status", "completed")
            .gte("timestamp", f"{d}T00:00:00")
            .lt("timestamp", f"{d}T23:59:59")
            .execute()
        )
        day_obj = datetime.strptime(d, "%Y-%m-%d")
        week.append({
            "date": d,
            "day": day_obj.strftime("%a"),
            "status": "ok" if checkin.data else ("pending" if i == 0 else "miss"),
            "isToday": i == 0,
        })

    compliance = sum(1 for w in week if w["status"] == "ok")

    alerts = (
        supabase.table("alerts")
        .select("*")
        .eq("parent_id", parent_id)
        .order("created_at", desc=True)
        .limit(5)
        .execute()
    )

    alert_list = [
        {"type": a["alert_type"], "message": "Check-in missed", "time": a["created_at"][:10]}
        for a in alerts.data
    ]

    return {
        "parent_name": p["name"],
        "city": p["city"],
        "today_checkin": bool(today_checkin.data),
        "compliance_7d": compliance,
        "week": week,
        "alerts": alert_list,
    }

# ── Escalation ───────────────────────────────────────
def send_morning_whatsapp():
    print(f"Sending morning WhatsApp at {datetime.now()}")
    parents_result = supabase.table("parents").select("*").execute()

    for parent in parents_result.data:
        if twilio_client:
            try:
                twilio_client.messages.create(
                    body=f"🌅 CareLink: Namaskar {parent['name']} ji! Aaj theek hain? Reply karo *OK* ✅",
                    from_=f"whatsapp:+14155238886",
                    to=f"whatsapp:{parent['phone']}"
                )
                print(f"Morning message sent to {parent['name']}")
            except Exception as e:
                print(f"WhatsApp error for {parent['name']}: {e}")


def check_missed_checkins():
    print(f"Running escalation check at... {datetime.now()}")
    today = date.today().isoformat()
    parents_result = supabase.table("parents").select("*").execute()

    for parent in parents_result.data:
        parent_id = parent["id"]
        parent_name = parent["name"]

        checkin = supabase.table("checkins")\
            .select("*")\
            .eq("parent_id", parent_id)\
            .eq("status", "completed")\
            .gte("timestamp", f"{today}T00:00:00")\
            .execute()

        if not checkin.data:
            print(f"ALERT: {parent_name} ne aaj checkin nahi kiya!")

            # Auth user se phone nikalo
            try:
                user_data = supabase.auth.admin.get_user_by_id(parent["user_id"])
                child_phone = user_data.user.phone if user_data.user.phone else "+918002933460"
                child_name = user_data.user.email
            except:
                child_phone = None
                child_name = "Unknown"

            supabase.table("alerts").insert({
                "parent_id": parent_id,
                "alert_type": "missed_checkin",
                "status": "sent",
                "escalation_level": 1
            }).execute()

            if twilio_client and child_phone:
                try:
                    message = twilio_client.messages.create(
                        body=f"CareLink Alert: {parent_name} ne aaj check-in nahi kiya. Unse contact karein.",
                        from_=os.getenv("TWILIO_NUMBER"),
                        to=child_phone
                    )
                    print(f"SMS sent! SID: {message.sid}")
                except Exception as sms_error:
                    print(f"SMS ERROR: {sms_error}")

scheduler = BackgroundScheduler()
scheduler.add_job(send_morning_whatsapp, "cron", hour=9, minute=0)
scheduler.add_job(check_missed_checkins, "cron", hour=21, minute=0)
scheduler.start()

@app.on_event("shutdown")
def shutdown():
    scheduler.shutdown()
