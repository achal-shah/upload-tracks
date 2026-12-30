"""
MIT License

Copyright (c) 2026 Achal Shah

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
"""

import configparser
import json
import math
import msal
import signal
import sys
import requests
import threading
import time

from datetime import datetime, timedelta, timezone
from dataclasses import dataclass, field
from typing import Dict, Any

# Configuration parameters
device_id: int
target_host: str
data_retrieval_interval_seconds: float
data_cleanup_interval_minutes: int
plane_out_of_sight_interval_seconds: int
function_uri: str
mode_rest: bool
use_auth: bool = True
tenant_id: str
client_id: str
client_secret: str
flights_api_client_id: str

# Globals
nextfire = time.time()
done = False
done_event = threading.Event()
seen_flights = {}
device_client: None
msal_app = None

@dataclass
class PositionInformationDto:
    """Struct to capture position information."""
    Timestamp: datetime
    Latitude: float
    Longitude: float
    Heading: float
    Altitude: int

    def as_dict(self):
        my_fields = {
            "Latitude": self.Latitude,
            "Longitude": self.Longitude,
            "Heading": self.Heading,
            "Altitude": self.Altitude,
            "Timestamp": self.Timestamp.isoformat() if self.Timestamp is not None else None
        }
        return my_fields

@dataclass
class FlightInformationDto:
    """Struct to capture flight information."""
    LastSeenTimestamp: datetime = datetime.min.replace(tzinfo=timezone.utc)
    FirstSeenTimestamp: datetime = datetime.min.replace(tzinfo=timezone.utc)
    UploadedTime: datetime = datetime.min.replace(tzinfo=timezone.utc)
    ModeSCode: str = ""
    Location: str = ""
    FlightNumber: str = ""
    Positions: list[PositionInformationDto] = field(default_factory=list)
    AscentCount: int = 0

    def to_dictionary(self):
        my_fields = {
            "ModeSCode": self.ModeSCode,
            "Location": self.Location,
            "FlightNumber": self.FlightNumber,
            "Positions": [position.as_dict() for position in self.Positions] if self.Positions is not None else [],
            "FirstSeenTimestamp": self.FirstSeenTimestamp.isoformat() if self.FirstSeenTimestamp is not None else None,
            "UploadedTime": self.UploadedTime.isoformat() if self.UploadedTime is not None else None
        }
        return my_fields

def signal_handler(signum, frame):
    """ Handles termination signals from the keyboard or the OS"""
    global done

    if (signum == signal.SIGINT.value):
        print("ctr-c pressed")
    elif (signum == signal.SIGTERM.value):
        print("termination signal")

    done = True


def get_altitude(flight_record):
    """Gets the altitude from the flight record, preferring the barometric."""
    altitude = 0
    if ('alt_baro' in flight_record):
        if (flight_record['alt_baro'] != 'ground') and (flight_record['alt_baro'] != ''):
            altitude = flight_record['alt_baro']
    elif ('alt_geom' in flight_record):
        if (flight_record['alt_geom'] != 'ground') and (flight_record['alt_geom'] != ''):
            altitude = flight_record['alt_geom']
    return altitude


def cleanup_seen_flights(seen_flights):
    """Removes flights from the global dictionary after they have been uploaded and 5 minutes have passed."""

    remove_list = []
    for flight in seen_flights.values():
        if (flight.UploadedTime != datetime.min.replace(tzinfo=timezone.utc)):
            uploaded_time = flight.UploadedTime
            if (datetime.now(timezone.utc) > uploaded_time + timedelta(minutes = data_cleanup_interval_minutes)):
                remove_list.append(flight.ModeSCode)

    for item in remove_list:
        if item in seen_flights:
            # print("Removing flight " + item + " from seen flights")
            del seen_flights[item]
        # print("Seen flights count: " + str(len(seen_flights)))


def populate_flight_info(flight_info: FlightInformationDto, flight_record, now):
    """Populates a flight information structure from the raw flight record received."""
    modeSCode = flight_record['hex'].strip()
    flightNumber = flight_record['flight'].strip()
    if flight_info.ModeSCode == '' and modeSCode != '':
        flight_info.ModeSCode = modeSCode
    if flight_info.FlightNumber == '' and flightNumber != '':
        flight_info.FlightNumber = flightNumber
    if flight_info.Location == '' and device_id != '':
        flight_info.Location = str(device_id)

    """Updates the altitude, position, heading and time seen information from the flight record."""
    altitude = get_altitude(flight_record)
    
    if ('lat' in flight_record
        and 'lon' in flight_record
        and 'track' in flight_record
        and altitude != 0):
        position = PositionInformationDto(
            Latitude=flight_record["lat"],
            Longitude=flight_record["lon"],
            Heading=flight_record["track"],
            Altitude=altitude,
            Timestamp=(now - timedelta(seconds=flight_record["seen"]))
        )

        if len(flight_info.Positions) != 0:
            if (position.Timestamp <= flight_info.Positions[-1].Timestamp):
                return;

        flight_info.LastSeenTimestamp = position.Timestamp
        if (flight_info.FirstSeenTimestamp == datetime.min.replace(tzinfo=timezone.utc)):
            flight_info.FirstSeenTimestamp = position.Timestamp
        flight_info.Positions.append(position)



def upload_flight_records(upload_list, retries = 5):
    if (len(upload_list) > 0):
        headers = {
            "Connection": "close"
        }
        if use_auth:
            access_token = get_token()
            if not access_token:
                # Reset so the records will be processed the next time around
                for fd in upload_list:
                    missed_flight = seen_flights.get(fd['ModeSCode'])
                    if missed_flight is not None:
                        missed_flight.UploadedTime = datetime.min.replace(tzinfo=timezone.utc)
                return None
            headers["Authorization"] = f"Bearer {access_token}"
        for attempt in range(retries):
            try:
                resp = requests.post(function_uri, json=upload_list, headers=headers)
                if (resp.status_code != 200 and resp.status_code != 202 and resp.status_code != 201):
                    print("Return code " + str(resp.status_code))
                return None
            except Exception as e:
                print("Attempt " + str(attempt + 1) + " Exception while sending " + json.dumps(upload_list))
                print(e)

        # Final attempt with a fresh session
        try:
            s = requests.Session()
            return s.post(function_uri, json=upload_list, headers=headers)
        except Exception as e:
            print("Exception while sending " + json.dumps(upload_list))
            print(e)
            #reset so the records will be processed the next time around
            for fd in upload_list:
                missed_flight = next(f for f in seen_flights.values() if (f.FlightNumber == fd['FlightNumber']))
                missed_flight.UploadedTime = datetime.min.replace(tzinfo=timezone.utc)
        return None


def process_flight_records(flights):
    """Processes flight records received from the Pi.

    The records are extracted from the json and each is processed. If it is not complete, it is passed over.
    """
    global seen_flights

    records = flights["aircraft"]
    epoch_time = flights["now"]
    now = datetime.fromtimestamp(math.floor(epoch_time), timezone.utc)

    for value in records:
        if ('flight' not in value): continue
        if ('hex' not in value): continue
        if ('seen' not in value): continue
        
        seen_ago = value['seen']

        flight_info_dto = None
        if (value['hex'] in seen_flights):  # have we already seen this flight?
            flight_info_dto = seen_flights[value['hex']]
        else:
            flight_info_dto = FlightInformationDto()
        populate_flight_info(flight_info_dto, value, now)

        if (flight_info_dto.UploadedTime != datetime.min.replace(tzinfo=timezone.utc)): continue # the record has already been uploaded, so ignore
        if (flight_info_dto.ModeSCode not in seen_flights):
            seen_flights[flight_info_dto.ModeSCode] = flight_info_dto

    upload_list = []
    # Get upload list ready - flight is uploaded if we haven't seen it or can't see it any more, i.e. it is not in current_flights
    for flight in seen_flights.values():
        if ((flight.UploadedTime == datetime.min.replace(tzinfo=timezone.utc)) and (flight.LastSeenTimestamp != datetime.min.replace(tzinfo=timezone.utc)) and
        datetime.now(timezone.utc) > (flight.LastSeenTimestamp + timedelta(seconds=plane_out_of_sight_interval_seconds))):
            flight.UploadedTime = datetime.now(timezone.utc)
            upload_list.append(flight.to_dictionary())
            # print("Flight " + flight.FlightNumber + " has been uploaded at " + flight.UploadedTime.isoformat() + " with last seen timestamp of " + flight.LastSeenTimestamp.isoformat())
            # for position in flight.Positions:
            #     print("Timestamp: " + position.Timestamp.isoformat() + " Lat: " + str(position.Latitude) + " Lon: " + str(position.Longitude) + " Alt: " + str(position.Altitude) + " Heading: " + str(position.Heading))
    
    # Upload
    if (len(upload_list) > 0):
        upload_flight_records(upload_list)

    # Cleanup
    cleanup_seen_flights(seen_flights)


def handle_timer(request_uri):
    """Handle the periodic timer callback
    This function is called every 10 seconds to retrieve and
    process plane data.
    """
    global nextfire
    global done
    global done_event

    if (done):
        print ('Exiting...')
        done_event.set()
        return
    r = requests.get(request_uri)
    if (r.status_code == requests.codes.ok):
        flights = r.json()
        process_flight_records(flights)
        
    
    nextfire += data_retrieval_interval_seconds
    threading.Timer(nextfire - time.time(), handle_timer, [request_uri]).start()

def get_token():
    """Acquire an access token using MSAL (client credentials flow)."""
    global msal_app

    try:
        if msal_app is None:
            authority = f"https://login.microsoftonline.com/{tenant_id}"
            msal_app = msal.ConfidentialClientApplication(
                client_id,
                authority=authority,
                client_credential=client_secret
            )

        scopes = [f"api://{flights_api_client_id}/.default"]

        # acquire_token_for_client checks the MSAL token cache first and only calls
        # Microsoft Entra ID on a cache miss (MSAL Python >= 1.23).
        result = msal_app.acquire_token_for_client(scopes)
    except Exception as e:
        print(f"Exception while acquiring token: {e}")
        return None

    if not result or not result.get("access_token"):
        print("Failed to acquire token.")
        if result:
            print(result.get("error_description") or result.get("error"))
        return None

    return result["access_token"]

def get_configuration(config_file):
    global device_id
    global target_host
    global data_retrieval_interval_seconds
    global data_cleanup_interval_minutes
    global plane_out_of_sight_interval_seconds
    global function_uri
    global mode_rest
    global use_auth
    global tenant_id
    global client_id
    global client_secret
    global flights_api_client_id

    config = configparser.ConfigParser()
    config.read(config_file)

    target_host = config['DEFAULT']['TargetHost']
    data_retrieval_interval_seconds = int(config['DEFAULT']['DataRetrievalIntervalSeconds'])
    data_cleanup_interval_minutes = int(config['DEFAULT']['DataCleanupIntervalMinutes'])
    plane_out_of_sight_interval_seconds = int(config['DEFAULT']['PlaneOutOfSightIntervalSeconds'])
    device_id = int(config['DEVICE']['DeviceId'])
    function_uri = config['REST']['FunctionUri']
    use_auth = config['REST'].getboolean('UseAuth', fallback=True)
    if use_auth:
        tenant_id = config['REST']['TenantId']
        client_id = config['REST']['ClientId']
        client_secret = config['REST']['ClientSecret']
        flights_api_client_id = config['REST']['FlightsApiClientId']

def main():
    global done_event
    global device_client
    global device_connection_string

    signal.signal(signal.SIGINT, signal_handler)
    signal.signal(signal.SIGTERM, signal_handler)

    if (len(sys.argv) > 1):
        config_file = sys.argv[1]
        get_configuration(config_file)
    else:
        print("Missing configuration file.")
        exit(0)
    
    request_uri = 'http://{}:8080/data/aircraft.json'.format(target_host)

    handle_timer(request_uri)
    done_event.wait()

if __name__ == "__main__":
    main()
