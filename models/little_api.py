import requests
import json
import logging
from datetime import datetime
import pytz
from urllib.parse import urlparse, parse_qsl, urlencode, urlunparse

from odoo import _
from odoo.exceptions import UserError

_logger = logging.getLogger(__name__)


class LittleApi:
    """
    Proxy class to make calls to Little Cab API.
    """

    def __init__(self, carrier):
        self.carrier = carrier

    def _get_access_token(self):
        """
        Obtain an access token from Little Cab using Basic Auth.
        """
        url = self.carrier.little_auth_url
        if 'africaget' in (url or ''):
            raise UserError(_(
                "There seems to be a typo in the Little Cab Auth URL. "
                "Please check the configuration for the delivery carrier. "
                "It should contain 'little.africa', not 'little.africaget'."))
        if not url:
            raise UserError(_(
                "The Little Cab Auth URL is not set on the delivery carrier. "
                "Please configure it."))

        # Credentials are restricted to admins; read them with sudo so
        # non-admin users can still create deliveries without seeing them.
        carrier_sudo = self.carrier.sudo()
        username = carrier_sudo.little_cab_username
        password = carrier_sudo.little_cab_password

        if not username or not password:
            raise UserError(_(
                "Little Cab Username and/or Password are not set on the "
                "delivery carrier."))

        try:
            _logger.info(f"Little Cab Auth Request: GET {url}")
            response = requests.get(url, auth=(username, password), timeout=15)
            response.raise_for_status()

            # Try to parse as JSON, but fall back to raw text if it fails
            try:
                response_json = response.json()
                token = response_json.get(
                    "token") or response_json.get("access_token")
            except json.JSONDecodeError:
                token = response.text.strip()

            if not token:
                _logger.error(
                    "Little Cab Auth Response did not contain a token. "
                    f"Response: {response.text}")
                return None

            _logger.info("Successfully obtained Little Cab access token.")
            return token
        except requests.exceptions.RequestException as e:
            error_body = e.response.text if e.response else "No Response Body"
            _logger.error(
                f"Little Cab API Error (Auth): {e} - Response: {error_body}")
            return None

    def _make_request(self, method, endpoint, payload=None, extra_headers=None):
        """
        Generic method to make authorized requests to the Little Cab API.
        """
        token = self._get_access_token()
        if not token:
            return None

        base_url = self.carrier.little_cab_base_url
        if 'africaget' in (base_url or ''):
            raise UserError(_(
                "There seems to be a typo in the Little Cab API Base URL. "
                "Please check the configuration for the delivery carrier. "
                "It should contain 'little.africa', not 'little.africaget'."))
        if not base_url:
            raise UserError(_(
                "The Little Cab API Base URL is not set on the delivery "
                "carrier. Please configure it."))

        url = f"{base_url}{endpoint}"
        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {token}",
        }
        if extra_headers:
            headers.update(extra_headers)

        # Capture the time we start the request (Africa/Nairobi, UTC+3) for logging.
        nairobi_tz = pytz.timezone("Africa/Nairobi")
        start_time = datetime.now(nairobi_tz)
        start_iso = start_time.isoformat()

        try:
            _logger.info(
                f"Little Cab Request at {start_iso} UTC: {method.upper()} {url} - Payload: {json.dumps(payload)}"
            )

            # Use a higher timeout (3 minutes) for Little Cab core API calls
            # to align with Little's recommendation and avoid client-side
            # timeouts while they are still dispatching a driver.
            if method.upper() == 'POST':
                response = requests.post(
                    url, headers=headers, json=payload, timeout=180
                )             
                _logger.info(
                    f"Little Cab POST Response at {datetime.now(nairobi_tz).isoformat()} UTC (duration {(datetime.now(nairobi_tz) - start_time).total_seconds():.3f}s): {response.text}"
                )
            elif method.upper() == 'GET':
                response = requests.get(
                    url, headers=headers, params=payload, timeout=180
                )
            else:
                _logger.error(f"Unsupported HTTP method '{method}' in _make_request")
                return None

            response.raise_for_status()

            end_time = datetime.now(nairobi_tz)
            end_iso = end_time.isoformat()
            duration = (end_time - start_time).total_seconds()

            _logger.info(
                f"Little Cab Response at {end_iso} UTC (duration {duration:.3f}s): {response.text}"
            )
            return response.json()
        except requests.exceptions.Timeout as e:
            end_time = datetime.now(nairobi_tz)
            end_iso = end_time.isoformat()
            duration = (end_time - start_time).total_seconds()

            _logger.error(
                f"Little Cab API Timeout at {end_iso} UTC (duration {duration:.3f}s): "
                f"The request exceeded the timeout limit. URL: {url}"
            )

            user_friendly_message = (
                "The request to Little Cab timed out after waiting for a response. "
                "This can happen when Little Cab's service is slow or overloaded. "
                "The booking may still be processing on their end. Please check the "
                "delivery status in a few minutes, or try creating the booking again."
            )
            raise UserError(_(user_friendly_message))
        except requests.exceptions.RequestException as e:
            end_time = datetime.now(nairobi_tz)
            end_iso = end_time.isoformat()
            duration = (end_time - start_time).total_seconds()

            error_response_text = "No Response Body"
            status_code = "N/A"
            if e.response is not None:
                status_code = e.response.status_code
                try:
                    # Attempt to parse JSON. If it fails, fall back to raw text.
                    error_json = e.response.json()
                    error_response_text = json.dumps(error_json)
                except json.JSONDecodeError:
                    # This will handle HTML error pages or empty responses
                    error_response_text = e.response.text

            _logger.error(
                f"Little Cab API Error (Status: {status_code}) at {end_iso} UTC "
                f"(duration {duration:.3f}s): {e} - Response: {error_response_text}"
            )

            # Check if the error message contains timeout information
            error_str = str(e).lower()
            error_response_lower = error_response_text.lower()
            is_timeout_error = (
                "timeout" in error_str or 
                "timeout" in error_response_lower or
                status_code == 504
            )

            # We will now raise a UserError to show a clean message to the user.
            if is_timeout_error:
                user_friendly_message = (
                    "The request to Little Cab timed out. This can happen when their "
                    "service is slow or overloaded. The booking may still be processing "
                    "on their end. Please check the delivery status in a few minutes, "
                    "or try creating the booking again."
                )
            elif status_code == 500:
                user_friendly_message = (
                    "Little Cab's server returned an error (HTTP 500). This is usually "
                    "a temporary issue on their side. Please try again in a few minutes."
                )
            elif error_response_text and "No Response Body" not in error_response_text:
                # Try to extract a meaningful message from the error response
                if "message" in error_response_text.lower():
                    user_friendly_message = (
                        f"Received an error from Little Cab (HTTP {status_code}): "
                        f"{error_response_text}"
                    )
                else:
                    user_friendly_message = (
                        f"The Little Cab service returned an error (HTTP {status_code}). "
                        "Please try again later or contact support if the issue persists."
                    )
            else:
                user_friendly_message = (
                    f"The Little Cab service is currently unavailable (HTTP {status_code}). "
                    "Please try again later."
                )

            raise UserError(_(user_friendly_message))

    def get_price_estimation(self, pickup, dropoff, mobile):
        """
        Get a price estimation for a delivery using GET request as per
        documentation.
        """
        token = self._get_access_token()
        if not token:
            return None

        base_url = self.carrier.little_cab_base_url
        if not base_url:
            raise UserError(_(
                "The Little Cab API Base URL is not set on the delivery "
                "carrier. Please configure it."))

        endpoint = "/service/ride/estimate"
        url = f"{base_url}{endpoint}"
        headers = {
            "Authorization": f"Bearer {token}",
        }

        from_latlng = f"{pickup['latitude']},{pickup['longitude']}"
        to_latlng = f"{dropoff['latitude']},{dropoff['longitude']}"

        # Clean and format mobile number for Kenyan format (254xxxxxxxxx)
        if mobile:
            mobile = ''.join(filter(str.isdigit, mobile))
            if mobile.startswith('0') and len(mobile) == 10:
                mobile = '254' + mobile[1:]
            elif len(mobile) == 9:  # Handle cases like 726760303
                mobile = '254' + mobile

        params = {
            'from_latlng': from_latlng,
            'to_latlng': to_latlng,
            'mobile': mobile,
        }

        try:
            _logger.info(f"Little Cab Request: GET {url} - Params: {params}")
            response = requests.get(
                url, headers=headers, params=params, timeout=15)
            response.raise_for_status()
            _logger.info(f"Little Cab Response: {response.text}")
            return response.json()
        except requests.exceptions.RequestException as e:
            error_body = e.response.text if e.response else "No Response Body"
            _logger.error(
                f"Little Cab API Error (Estimation): {e} - "
                f"Response: {error_body}")
            return None
        except json.JSONDecodeError:
            _logger.error(
                "Little Cab API Error (Estimation): Failed to decode JSON "
                f"from response: {response.text}")
            return None

    def _format_phone_number(self, number_str):
        """Helper to format phone numbers to 254... format."""
        if not number_str:
            return ""
        number_str = ''.join(filter(str.isdigit, number_str))
        if number_str.startswith('0') and len(number_str) == 10:
            return '254' + number_str[1:]
        # Handle cases like 726760303
        if len(number_str) == 9 and not number_str.startswith('254'):
            return '254' + number_str
        return number_str

    def create_trip(self, order, pickup_address, dropoff_address, pickup_coords, dropoff_coords):
        """
        Create a new delivery trip using the Book Ride V2 endpoint.
        """
        # --- Get required IDs and Configuration ---
        corporate_id = self.carrier.little_cab_corporate_id
        if corporate_id and len(corporate_id) < 13:
            raise UserError(_(
                "The configured Little Cab Corporate ID ('%s') is too short. "
                "It must be at least 13 characters long."
            ) % corporate_id)

        vehicle_type = self.carrier.little_cab_vehicle_type
        if not vehicle_type:
            raise UserError(
                _("The Vehicle Type is not set on the delivery carrier."))

        callback_url = self.carrier.little_cab_x_callback_url
        if not callback_url:
            raise UserError(
                _("The Callback URL is not set on the delivery carrier."))
        # Little Cab webhooks won't have Odoo cookies for db selection.
        # Ensure callback includes `?db=<dbname>` for multi-db setups.
        try:
            parsed = urlparse(callback_url)
            query = dict(parse_qsl(parsed.query, keep_blank_values=True))
            query.setdefault('db', self.carrier.env.cr.dbname)
            callback_url = urlunparse(parsed._replace(query=urlencode(query)))
        except Exception:
            pass

        # --- Format Phone Numbers ---
        rider_mobile = self._format_phone_number(
            pickup_address.phone or pickup_address.mobile)
        recipient_mobile = self._format_phone_number(
            dropoff_address.phone or dropoff_address.mobile)

        if not rider_mobile or not recipient_mobile:
            raise UserError(_(
                "Both the pickup (rider) and dropoff (recipient) contacts "
                "must have a phone number."))

        # --- Build the complex payload ---
        rider_email = pickup_address.email or "no-reply@janibeauty.com"

        driver_email = self.carrier.little_cab_preferred_driver.email if self.carrier.little_cab_preferred_driver else ""

        dropoff_address_str = dropoff_address.contact_address_complete or f"{dropoff_address.street or ''}, {dropoff_address.city or ''}"

        payload = {
            "type": "CORPORATE",
            "driver": driver_email,
            "rider": {
                "mobileNumber": rider_mobile,
                "name": pickup_address.name or "Jani Beauty Rider",
                "email": rider_email,
                "picture": "https://www.janibeauty.com/wp-content/uploads/2024/03/cropped-favicon-jani-192x192.png"
            },
            "skipDrivers": [],
            "vehicle": {
                "type": self.carrier.little_cab_vehicle_type,
                "details": {
                    "itemCarried": "Delivery",
                    "size": "1",
                    "recipientName": dropoff_address.name,
                    "recipientMobile": self._format_phone_number(
                        dropoff_address.phone or dropoff_address.mobile
                    ),
                    "recipientAddress": dropoff_address_str,
                    "contactPerson": order.user_id.name or "Jani Beauty",
                    "deliveryNotes": order.name,
                    "typeOfAddress": "Home"
                }
            },
            "pickUp": {
                "latlng": f"{pickup_coords['latitude']},{pickup_coords['longitude']}",
                "address": pickup_address.contact_address_complete or f"{pickup_address.street or ''}, {pickup_address.city or ''}"
            },
            "dropOff": {
                "latlng": f"{dropoff_coords['latitude']},{dropoff_coords['longitude']}",
                "address": dropoff_address_str,
            },
            "dropOffs": [],
            "corporate": {
                "corporateId": corporate_id
            }
        }

        return self._make_request(
            'POST',
            '/service/ride/request-ride',
            payload=payload,
            extra_headers={"x-callback": callback_url})

    def cancel_trip(self, trip_id, reason=""):
        """
        Cancel an ongoing delivery using a POST request to a dynamic URL.
        """
        token = self._get_access_token()
        if not token:
            return None

        base_url = self.carrier.little_cab_base_url
        endpoint = f"/service/ride/{trip_id}/cancel"
        url = f"{base_url}{endpoint}"

        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {token}",
        }

        payload = {"reason": reason}

        try:
            _logger.info(f"Little Cab Cancel Request: POST {url} - Payload: {json.dumps(payload)}")
            response = requests.post(url, headers=headers, json=payload, timeout=30)
            response.raise_for_status()
            _logger.info(f"Little Cab Cancel Response: {response.text}")
            return response.json()
        except requests.exceptions.RequestException as e:
            error_response_text = "No Response Body"
            if e.response is not None:
                try:
                    error_json = e.response.json()
                    error_response_text = json.dumps(error_json)
                except json.JSONDecodeError:
                    error_response_text = e.response.text

            _logger.error(f"Little Cab API Error (Cancel): {e} - Response: {error_response_text}")
            return {
                "status": "error",
                "message": f"API Error: {e}\nDetails: {error_response_text}"
            }

    def track_trip(self, trip_id):
        """
        Track an existing delivery.
        """
        return self._make_request("GET", "/trip/track", payload={"trip_id": trip_id})

    def get_trip_status(self, trip_id):
        """
        Get the status for a specific trip using the correct endpoint.
        e.g., /service/ride/{tripId}/status
        """
        endpoint = f"/service/ride/{trip_id}/status"
        return self._make_request("GET", endpoint)
