from fastapi import FastAPI, HTTPException, Request
from dotenv import load_dotenv
from supabase import create_client
from twilio.rest import Client
from datetime import datetime, date
from apscheduler.schedulers.background import BackgroundScheduler
from pydantic import BaseModel
import os 

load_dotenv()
app = FastAPI()
supabase = create_client(
    os.getenv("SUPABASE_URL"),
    os.getenv("SUPABASE_KEY")
)

twilio_sid = os.getenv("TWILIO_ACCOUNT_SID")
twilio_token = os.getenv("TWILIO_AUTH_TOKEN")
twilio_client = Client(twilio_sid, twilio_token) if twilio_sid and twilio_token else None

@app.get("/")
def root():
    return {"status": "Carelink API is running!"}

class ParentsRegister(BaseModel):
    user_id: str
    name:str
    phone:str
    city:str
    has_smartphone:bool
    preferred_checkin_time: str = "09:00"

@app.post("/register-parents")
def register_parent(data: ParentsRegister):
    try:
        response = supabase.table("parents").insert({
            "user_id": data.user_id,
            "name": data.name,
            "phone": data.phone,
            "city": data.city,
            "has_smartphone": data.has_smartphone,
            "preferred_checkin_time": data.preferred_checkin_time,
        }).execute()

        return{"success": True, "data": response.data}
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))

@app.post("/missed-call-checkin")
async def missed_call_checkin(request: Request):
    try:
        form = await request.form()
        caller_number = form.get("CallFrom") or form.get("From")

        if not caller_number:
            raise HTTPException(status_code=400, detail="No caller number")

        # Debug log
        print(f"Caller number received: {caller_number}")

        # Parent dhundho
        result = supabase.table("parents").select("*").eq("phone", caller_number).execute()
        
        print(f"Supabase result: {result.data}")

        if not result.data or len(result.data) == 0:
            return {"status": "unknown caller", "phone": caller_number}

        parent_id = result.data[0]["id"]
        parent_name = result.data[0]["name"]

        # Checkin log karo
        supabase.table("checkins").insert({
            "parent_id": parent_id,
            "method": "missed_call",
            "status": "completed"
        }).execute()

        return {
            "status": "checkin logged",
            "parent": parent_name,
            "method": "missed_call"
        }

    except Exception as e:
        print(f"Error: {e}")
        raise HTTPException(status_code=400, detail=str(e))
        
#Escalation Logic 
def check_missed_checkins():
    print(f"Running escalation check at... {datetime.now()}")
    
    today = date.today().isoformat()
    
    # Variable name change kiya - parents_result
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
            
            user = supabase.table("users")\
                .select("phone, name")\
                .eq("id", parent["user_id"])\
                .execute()
            
            if user.data:
                child_phone = user.data[0]["phone"]
                child_name = user.data[0]["name"]
                
                supabase.table("alerts").insert({
                    "parent_id": parent_id,
                    "alert_type": "missed_checkin",
                    "status": "sent",
                    "escalation_level": 1
                }).execute()

                if twilio_client:
                   try:
                        message = twilio_client.messages.create(
                            body=f"CareLink Alert: {parent_name} ne aaj check-in nahi kiya. Unse contact karein.",
                            from_=os.getenv("TWILIO_NUMBER"),
                            to=child_phone
                        )
                        print(f"SMS sent! SID: {message.sid}")
                   except Exception as sms_error:
                        print(f"SMS ERROR: {sms_error}")

#Scheduler
scheduler = BackgroundScheduler()
scheduler.add_job(check_missed_checkins, 'cron', hour=21, minute=0)
scheduler.start()

@app.post("/test-escalation")
def test_escalation():
    check_missed_checkins()
    return {"status": "escalation check triggered"}