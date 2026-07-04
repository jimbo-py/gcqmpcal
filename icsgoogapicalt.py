import os 
import datetime
from playwright.sync_api import sync_playwright
from icalendar import Calendar, Event
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from google_auth_oauthlib.flow import InstalledAppFlow
import time 
import schedule 
from pydantic import BaseModel, field_validator, model_validator
from datetime import datetime, date
import pytz
from collections import defaultdict
from googleapiclient.errors import HttpError
import hashlib

TRAGET_URL = "http://mrbs.astro.caltech.edu/index.php"
DOWNLOAD_DIR = os.getcwd()
ICS_FILE = os.path.join(DOWNLOAD_DIR, "report.ics")

SCOPES=['https://www.googleapis.com/auth/calendar'] #might need to change
ROOM_CALENDAR_MAP = {
    "140":"acc20ad2cf1921a197174276bf87706213af395bc6634501713b457871e0ba88@group.calendar.google.com",
    "144":"d3dcef2e19bc37d53fac8a30a87b9586d6627f7114e37a62acc4d269cf7a0755@group.calendar.google.com",
    "301":"e185e03c9bf814da5e8711899d381fd019ce0a6579b98d69e84e3d6336e86f2e@group.calendar.google.com",
    "401":"3eb83cd36a01b8f58b28e92725c44a3759771658afb485450deb1ac63e7906bd@group.calendar.google.com", 
    # add more room -> calendar mappings here
}

count = 0

uidmapping = defaultdict(list) #future hashmap or table function implementation maybe? probably not. hash function is present


def download_ics_file():
  
  with sync_playwright() as p:
    print("Launching browser...")
    browser = p.chromium.launch(headless=False) # headless=False for debugging and viewing the browser
    context = browser.new_context(accept_downloads=True)
    page = context.new_page()
    
    page.goto(TRAGET_URL)
    page.locator("input[value='Log in']").click() # Click the login link
    #page.locator("input[name='username]").wait_for(state='visible')
    page.locator("input[name='username']").fill("jamesv")
    page.locator("input[name='password']").fill("F0RC@L26")
    #page.fill("input[name='jamesv']", os.environ.get("MRBS_USERNAME"))  # Fill in the username
    # page.fill("input[name='F0RC@L26']", os.environ.get("MRBS_PASSWORD"))  # Fill in the password
    # page.click("input[type='submit']")  # Click the login button
    page.get_by_role("group", name="Please log in").get_by_role("button", name="Log in").click()
    page.wait_for_load_state("networkidle")
    page.get_by_role("link", name="Report").click()  # Click the Reports link
    #page.locator("input[value='from_date']").click()
    #page.locator("class[name='flatpickr-day '][aria-label = '2026-06-28']").click()
    page.locator("input[name='output_format'][value='2']").click()  # Select the iCal report type
    with page.expect_download() as download_info: 
        page.locator("input[value='Run Report']").click()
    
    
    # print("Downloading ICS file...")
    # with page.expect_download() as download_info:
    #     page.click("button#run-report") # Click the submit button to download the report
        
        
    download = download_info.value # current call is to download entire report. probably will not be needed but I created the parser already so I will keep it. TOPIC FOR DISCUISSION THOUGH IF SAFETY IS A CONCERN.
    download.save_as(ICS_FILE)  # Save the downloaded file to the specified path
    print(f"ICS file downloaded to: {ICS_FILE}")
    browser.close()
    
def get_google_calendar_service():
    creds = None
    if os.path.exists('token.json'):
        creds = Credentials.from_authorized_user_file('token.json', SCOPES)
    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
        else:
            flow = InstalledAppFlow.from_client_secrets_file(
                'credentials.json', SCOPES)
            creds = flow.run_local_server(port=0)
        with open('token.json', 'w') as token:
            token.write(creds.to_json())
    service = build('calendar', 'v3', credentials=creds)
    return service
  
import json

UID_CACHE_FILE = os.path.join(DOWNLOAD_DIR, "uid_cache.json")

def load_uid_cache():
    if os.path.exists(UID_CACHE_FILE):
        with open(UID_CACHE_FILE, 'r') as f:
            return json.load(f)
    return {}

def save_uid_cache(uid_map):
    with open(UID_CACHE_FILE, 'w') as f:
        json.dump(uid_map, f)


class ICSEvent(BaseModel): 
    summary: str
    description: str  # data model, defines valid calendar and enforces structure
    location: str
    uid: str
    dtstart: datetime
    dtend: datetime
    timezone: str = "UTC"

    @field_validator('summary', mode='before')  #@field_validator allows for larger search of corruption or issues. 
    @classmethod
    def default_summary(cls, v):
        return str(v) if v else "No Title"

    @field_validator('dtstart', 'dtend', mode='before')
    @classmethod
    def coerce_to_datetime(cls, v):
        if isinstance(v, datetime):
            return v
        if isinstance(v, date):
            # All-day events — convert to datetime at 9am UTC
            return datetime(v.year, v.month, v.day, 9, 0, 0, tzinfo=pytz.UTC)
        raise ValueError(f"Cannot parse datetime: {v}")

    @model_validator(mode='after')
    def end_after_start(self):
        if self.dtend <= self.dtstart:
            raise ValueError(f"Event '{self.summary}' has dtend before dtstart")
        return self

    @classmethod
    def from_component(cls, component):
        dtstart = component.get('dtstart').dt
        dtend = component.get('dtend').dt
        tz = str(dtstart.tzinfo) if isinstance(dtstart, datetime) and dtstart.tzinfo else "UTC"
        return cls(
            summary=component.get('summary', ''),
            description=component.get('description', ''),
            location = component.get('location', ''),
            uid=str(component.get('uid', '')),
            dtstart=dtstart,
            dtend=dtend,
            timezone=tz,
        )

    def to_gcal_body(self) -> dict:
        return {
            'summary': self.summary,
            'description': self.description,
            'location': self.location,
            'start': {'dateTime': self.dtstart.isoformat(), 'timeZone': self.timezone},
            'end': {'dateTime': self.dtend.isoformat(), 'timeZone': self.timezone},
            'extendedProperties': {
                'private': {'icsUID': self.uid}  # store UID so can look it up later
            }
        }

    def fingerprint(self) -> str:
        raw = f"{self.summary}|{self.dtstart}|{self.dtend}|{self.description} |{self.location}"
        return hashlib.md5(raw.encode()).hexdigest()
def get_target_calendars(location_str):
    """Only process Ginsburg building events. Always sync to primary, plus matching room calendar."""
    if "Ginsburg" not in location_str:
        return []  # not in the building we care about, skip entirely

    targets = ['primary']
    for room_key, cal_id in ROOM_CALENDAR_MAP.items():
        if room_key in location_str:
            targets.append(cal_id)
    return targets

def cache_key(uid, calendar_id):
    return f"{uid}::{calendar_id}"

def parse_and_upload_Ics():
    service = get_google_calendar_service()
    existing_events = load_uid_cache()

    all_calendars = ['primary'] + list(ROOM_CALENDAR_MAP.values())

    if not existing_events:
        for calendar_id in all_calendars:
            page_token = None
            while True:
                events = service.events().list(
                    calendarId=calendar_id,
                    privateExtendedProperty='icsUID=*',
                    pageToken=page_token
                ).execute()
                for e in events.get('items', []):
                    uid = e.get('extendedProperties', {}).get('private', {}).get('icsUID')
                    if uid:
                        key = cache_key(uid, calendar_id)
                        existing_events[key] = {"gcal_id": e['id'], "fingerprint": None}
                page_token = events.get('nextPageToken')
                if not page_token:
                    break
        save_uid_cache(existing_events)

    seen_keys = set()

    with open(ICS_FILE, 'rb') as f: #BINARY READ MODE, NOT TEXT MODE. ics file is binary. Acutally may not be needed but I wont risk it. 
        gcal = Calendar.from_ical(f.read())
        for component in gcal.walk():
            if component.name != "VEVENT":
                continue

            location = component.get('LOCATION') 
            location_str = str(location) if location else ''

            target_calendars = get_target_calendars(location_str)
            if not target_calendars:
                continue  # not a Ginsburg event, skip

            event = ICSEvent.from_component(component)
            event_body = event.to_gcal_body()
            uid = event.uid
            new_fp = event.fingerprint()

            for calendar_id in target_calendars: # nested loop has me a bit worried on time complexity, but should be fine for the number of events we expect.
                key = cache_key(uid, calendar_id) #EVENTS ARE PUSHED TO PRIMARY CALENDAR AND ROOM CALENDAR. IF EVENT IS IN BOTH, IT WILL BE UPDATED IN BOTH. IF EVENT IS ONLY IN ONE, IT WILL BE INSERTED INTO THE OTHER. IF EVENT IS DELETED FROM ICS, IT WILL BE DELETED FROM BOTH.
                seen_keys.add(key) #copiolt keeps one filling in my comments: IT'S PISSING ME OFF IT LITERALLY FILLED THIS IN FOR ME. I DIDN'T ASK FOR IT. I HATE IT. I HATE IT. I HATE IT. I HATE IT. I HATE IT. I HATE IT. I HATE IT. I HATE IT. I HATE IT. I HATE IT. I HATE IT. I HATE

                if key in existing_events:
                    cached = existing_events[key]
                    if new_fp != cached["fingerprint"]:
                        service.events().update( # finger prints seem to be working correctly even with the change. 
                            calendarId=calendar_id,
                            eventId=cached["gcal_id"],
                            body=event_body
                        ).execute()
                        existing_events[key]["fingerprint"] = new_fp
                        save_uid_cache(existing_events)
                        print(f"Updated ({calendar_id}): {event.summary}")
                    else:
                        print(f"Unchanged ({calendar_id}): {event.summary}")
                else:
                    result = service.events().insert(
                        calendarId=calendar_id,
                        body=event_body
                    ).execute()
                    existing_events[key] = {"gcal_id": result['id'], "fingerprint": new_fp}
                    save_uid_cache(existing_events)
                    print(f"Inserted ({calendar_id}): {event.summary}")

  
    stale_keys = set(existing_events) - seen_keys
    for key in stale_keys:
        cached = existing_events[key]
        uid, calendar_id = key.split("::", 1)
        service.events().delete(
            calendarId=calendar_id,
            eventId=cached["gcal_id"]
        ).execute()
        del existing_events[key]
        print(f"Deleted ({calendar_id}): {uid}")

    if stale_keys:
        save_uid_cache(existing_events)


# def execute_with_backoff(request):
#     max_retries = 5
#     for attempt in range(max_retries):
#         try:
#             return request.execute()
#         except HttpError as error:
#             # checking for 403 (Rate Limit) or 429 (Too Many Requests) or 503 (Server Overloaded)
#             if error.resp.status in [403, 429, 503]:
#                 wait_time = (2 ** attempt)  # 1s, 2s, 4s, 8s, 16s...
#                 print(f"Rate limited or timed out. Retrying in {wait_time} seconds...")
#                 time.sleep(wait_time)
#             else:
#                 raise error  # Raise immediately if it's a structural error (like bad syntax)
#     raise Exception("Failed after maximum retries due to persistent rate limiting.")
# event = {
#     'summary': 'ICS Imported Event',
#     'location': 'Virtual / Online',
#     'description': 'Event synchronized from your ICS file.',
#     'start': {
#         'dateTime': '2026-07-01T10:00:00',  # Must be ISO 8601 string format
#         'timeZone': 'America/New_York',
#     },
#     'end': {
#         'dateTime': '2026-07-01T11:00:00',
#         'timeZone': 'America/New_York',
#     },
# }

# service = get_google_calendar_service()                
# request = service.events().insert(calendarId='primary', body=event)
# response = execute_with_backoff(request)


if __name__ == "__main__":
    def sync():
        download_ics_file()
        parse_and_upload_Ics()
    sync()
    
    schedule.every(1).minutes.do(sync)
    while True: 
        schedule.run_pending()
        time.sleep(30)
    #schedule.every(15).minutes.do(download_ics_file)
    #schedule.every(15).minutes.do(parse_and_upload_Ics)
          
          
          #I love github copilot so much please don't hurt my family microsoft