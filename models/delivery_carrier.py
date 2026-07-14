# -*- coding: utf-8 -*-

import logging
import requests
import json
from datetime import datetime, timedelta, timezone
from markupsafe import Markup

from odoo import fields, models, _
from odoo.exceptions import UserError

from .little_api import LittleApi
from ..controllers.main import LittleCarrierController

_logger = logging.getLogger(__name__)


class DeliveryCarrier(models.Model):
    _inherit = "delivery.carrier"

    delivery_type = fields.Selection(
        selection_add=[("little_cab", "Little Cab")],
        ondelete={"little_cab": "set default"},
    )

    little_cab_username = fields.Char("Little Cab Username")
    little_cab_password = fields.Char(
        "Little Cab Password", groups="base.group_system")
    little_cab_base_url = fields.Char(
        "Little Cab API URL", default="https://integration.little.africa")
    little_auth_url = fields.Char(
        "Little Cab Auth URL",
        default="https://integration.little.africa/app/token")
    little_cab_corporate_id = fields.Char(string='Corporate ID', help="Your Little Cab Corporate ID.")
    little_cab_pickup_address = fields.Many2one(
        'res.partner',
        string='Default Pickup Address (Little Cab)',
        help="The default pickup address for Little Cab deliveries."
    )
    little_cab_pickup_latitude = fields.Float(
        string='Default Pickup Latitude (Little Cab)',
        default=-1.25228,
        help="Default latitude for the non-VMS pickup location."
    )
    little_cab_pickup_longitude = fields.Float(
        string='Default Pickup Longitude (Little Cab)',
        default=36.803294,
        help="Default longitude for the non-VMS pickup location."
    )
    little_cab_vehicle_type = fields.Selection(
                [
                    ('BASIC', 'Basic'),
                    ('LITTLEBODA', 'Little Boda'),
                    ('PARCELS', 'Parcels'),
                    ('DELIVERIES', 'Deliveries'),
                    ('COMFORT', 'Comfort'),
                    ('LADYBUG', 'Ladybug'),
                    ('COMFORT+', 'Comfort+'),
                    ('GOODS', 'Goods'),
                    ('TESTING', 'Testing')
                ],
                string="Vehicle Type",
                default="TESTING",
                required=True,
                help="Select the Little Cab vehicle type for this delivery."
            )
    little_cab_preferred_driver = fields.Many2one(
        'res.partner',
        string="Preferred Driver",
        help="Optional: If you want to request a specific driver, select their contact record here. "
             "The driver's email will be used for the API request.")
    little_cab_x_callback_url = fields.Char(
        "Callback URL",
        help="Webhook URL for Little Cab to send trip updates to.")
    little_cab_geocoding_provider = fields.Selection(
        selection=[
            ('osm', 'OpenStreetMap (Free)'),
            ('google', 'Google Maps'),
        ],
        string="Geocoding Provider",
        default='osm',
        required=True,
        help="Choose which geocoding service to use for converting addresses to coordinates.")
    little_cab_google_maps_api_key = fields.Char(
        string="Google Maps API Key",
        help="API key for Google Maps Geocoding service. Required when Geocoding Provider is set to Google Maps.")

    def _get_vms_partner(self):
        """
        Returns a partner record for the VMS location, creating it if it doesn't exist.
        This is a 'dummy' partner to hold the address and coordinate data.
        """
        vms_partner = self.env.ref('little_carrier.res_partner_vms_pickup', raise_if_not_found=False)
        if not vms_partner:
            # Using sudo() to create the record if it doesn't exist.
            # This should ideally be done in a data file.
            vms_partner = self.env['res.partner'].sudo().create({
                'name': 'Janibeauty (Village Market)',
                'street': 'Village Market, Limuru Road',
                'city': 'Nairobi',
                'country_id': self.env.ref('base.ke').id,
                'partner_latitude': -1.228375,
                'partner_longitude': 36.80489,
                'phone': '0203653510',
            })
            # Create an XML ID for it so we can find it next time
            self.env['ir.model.data'].sudo().create({
                'name': 'res_partner_vms_pickup',
                'module': 'little_carrier',
                'res_id': vms_partner.id,
                'model': 'res.partner',
            })
        return vms_partner

    def _get_little_cab_api(self):
        return LittleApi(self)

    def _get_google_maps_coordinates(self, partner):
        """
        Fetches coordinates for a partner using the configured geocoding provider.
        Saves the coordinates back to the partner record on success.
        Returns True if coordinates exist or were successfully fetched, False otherwise.
        """
        self.ensure_one()
        if partner.partner_latitude and partner.partner_longitude:
            return True

        address_parts = [
            partner.street,
            partner.city,
            partner.state_id.name if partner.state_id else None,
            partner.zip,
            partner.country_id.name if partner.country_id else None,
        ]
        address_string = ", ".join(filter(None, address_parts))

        if not address_string:
            _logger.warning(
                f"Cannot geocode partner '{partner.name}' (ID: {partner.id}) "
                "because the address is empty.")
            return False

        if self.little_cab_geocoding_provider == 'google':
            return self._geocode_via_google(partner, address_string)
        else:
            return self._geocode_via_osm(partner, address_string)

    def _geocode_via_google(self, partner, address_string):
        """Geocode using Google Maps Geocoding API."""
        if not self.little_cab_google_maps_api_key:
            _logger.error(
                "Google Maps API Key is not set for the Little Cab carrier.")
            return False

        api_key = self.little_cab_google_maps_api_key
        url = (f"https://maps.googleapis.com/maps/api/geocode/json?"
               f"address={address_string}&key={api_key}")

        try:
            response = requests.get(url, timeout=10)
            response.raise_for_status()
            data = response.json()

            if data['status'] == 'OK':
                location = data['results'][0]['geometry']['location']
                lat, lng = location['lat'], location['lng']
                partner.with_context(tracking_disable=True).write({
                    'partner_latitude': lat,
                    'partner_longitude': lng,
                })
                _logger.info(
                    "Successfully geocoded via Google Maps for partner "
                    f"'{partner.name}' (ID: {partner.id}).")
                return True
            else:
                _logger.error(
                    "Google Maps Geocoding failed for partner "
                    f"'{partner.name}': "
                    f"{data.get('error_message', data['status'])}")
                return False

        except requests.exceptions.RequestException as e:
            _logger.error(f"Error calling Google Maps Geocoding API: {e}")
            return False

    def _geocode_via_osm(self, partner, address_string):
        """Geocode using OpenStreetMap Nominatim (free, Kenya-biased)."""
        url = "https://nominatim.openstreetmap.org/search"
        params = {
            "q": address_string,
            "format": "json",
            "limit": 1,
            "countrycodes": "ke",
        }
        # Nominatim usage policy requires a descriptive User-Agent
        headers = {
            "User-Agent": "JaniBeauty-LittleCab/1.0 (odoo-delivery-carrier)"
        }

        try:
            response = requests.get(url, params=params, headers=headers, timeout=10)
            response.raise_for_status()
            results = response.json()

            if results:
                lat = float(results[0]["lat"])
                lng = float(results[0]["lon"])
                partner.with_context(tracking_disable=True).write({
                    'partner_latitude': lat,
                    'partner_longitude': lng,
                })
                _logger.info(
                    "Successfully geocoded via OpenStreetMap Nominatim for partner "
                    f"'{partner.name}' (ID: {partner.id}).")
                return True
            else:
                _logger.error(
                    "OpenStreetMap Nominatim returned no results for partner "
                    f"'{partner.name}' (address: '{address_string}').")
                return False

        except requests.exceptions.RequestException as e:
            _logger.error(f"Error calling OpenStreetMap Nominatim API: {e}")
            return False

    def _parse_little_error(self, response, default_msg=""):
        """Attempts to extract a user-friendly error from a Little Cab API response."""
        if not response:
            return _("Connection Error with Little Cab API.")

        try:
            message = response.get('message', '')

            # Add a specific check for the 'un-available' status
            if message == 'un-available':
                return _("The requested delivery is unavailable. The Trip ID may be incorrect, or the delivery may have expired.")

            if 'Details: ' in message:
                # This handles the specific nested JSON error format we've seen
                details_str = message.split('Details: ', 1)[1]
                details = json.loads(details_str)
                reason = details.get('reason', {})
                if reason.get('Message'):
                    # The most specific, user-friendly message is here
                    return reason['Message']

            # If we can't parse the details, the top-level message is the next best thing
            if message:
                return message
        except (json.JSONDecodeError, IndexError, TypeError) as e:
            _logger.warning("Could not parse deep Little Cab error response (%s): %s", e, response)
            # If parsing fails, fall back to the top-level message if it exists
            if response.get('message'):
                return response.get('message')

        # If all else fails, return the default message
        return default_msg or _("An unknown error occurred with the Little Cab API.")

    def _get_little_cab_pickup_partner(self, order=None, picking=None):
        """
        Determines the correct pickup partner for a Little Cab delivery.
        It prioritizes the picking's source location, then falls back to the
        sales order's warehouse, then the carrier default, and finally the company address.
        """
        source_location_name = ''
        if picking and picking.location_id:
            source_location_name = picking.location_id.display_name.lower()
        elif order and order.warehouse_id:
            source_location_name = order.warehouse_id.name.lower()

        if 'vms' in source_location_name or 'village market' in source_location_name:
            return self._get_vms_partner()

        # Fallback logic
        pickup_address = self.little_cab_pickup_address or self.company_id.partner_id
        if not pickup_address:
            raise UserError(_(
                "No pickup address is configured. Please set a 'Default "
                "Pickup Address' on the Little Cab shipping method, or set an "
                "address on your company record."))
        return pickup_address

    def little_cab_rate_shipment(self, order):
        _logger.info("--- Entering little_cab_rate_shipment ---")
        """
        Rates a shipment with Little Cab.
        This method is called by Odoo's delivery framework when the carrier's
        delivery_type is 'little_cab'.
        """
        little_api = self._get_little_cab_api()

        pickup_address = self._get_little_cab_pickup_partner(order=order)

        _logger.info(
            f"Attempting to geocode... Carrier: {self.display_name}, "
            f"Company Partner: {self.company_id.partner_id.name}, "
            f"Default Pickup: {self.little_cab_pickup_address.name}")

        # --- Automatic Geocoding ---
        # Geocode both pickup and dropoff addresses.
        # If either fails, return an error.
        if not self._get_google_maps_coordinates(pickup_address):
            provider_hint = _(
                "configure a Google Maps API Key"
            ) if self.little_cab_geocoding_provider == 'google' else _(
                "ensure the address is detailed enough for OpenStreetMap to resolve"
            )
            return {
                "success": False, "price": 0.0, "carrier_price": 0.0,
                "error_message": _(
                    "Could not determine coordinates for the pickup address: "
                    "%s. Please check the address details or %s.",
                    pickup_address.name, provider_hint),
                "warning_message": False,
            }

        dropoff_address = order.partner_shipping_id
        if not self._get_google_maps_coordinates(dropoff_address):
            provider_hint = _(
                "configure a Google Maps API Key"
            ) if self.little_cab_geocoding_provider == 'google' else _(
                "ensure the address is detailed enough for OpenStreetMap to resolve"
            )
            return {
                "success": False,
                "price": 0.0,
                "carrier_price": 0.0,
                "error_message": _(
                    "Could not determine coordinates for the customer's "
                    "delivery address: %s. Please check the address details "
                    "or %s.",
                    dropoff_address.name, provider_hint,
                ),
                "warning_message": False,
            }

        mobile = dropoff_address.phone or dropoff_address.mobile
        if not mobile:
            return {
                "success": False, "price": 0.0, "carrier_price": 0.0,
                "error_message": _(
                    "The customer does not have a phone number set, which is "
                    "required for Little Cab estimation."),
                "warning_message": False,
            }

        # We need to refresh the records in case they were updated by the
        # geocoding method
        pickup_address.invalidate_recordset()
        dropoff_address.invalidate_recordset()
        # --- End Automatic Geocoding ---

        _logger.info(
            f"Pickup Address: {pickup_address.name} "
            f"(Lat: {pickup_address.partner_latitude}, "
            f"Lon: {pickup_address.partner_longitude})")
        _logger.info(
            f"Dropoff Address: {dropoff_address.name} "
            f"(Lat: {dropoff_address.partner_latitude}, "
            f"Lon: {dropoff_address.partner_longitude})")

        pickup_details = {
            "latitude": pickup_address.partner_latitude,
            "longitude": pickup_address.partner_longitude,
        }
        dropoff_details = {
            "latitude": order.partner_shipping_id.partner_latitude,
            "longitude": order.partner_shipping_id.partner_longitude,
        }

        if not all([pickup_details['latitude'], pickup_details['longitude'],
                    dropoff_details['latitude'], dropoff_details['longitude']]):
            result = {
                "success": False,
                "price": 0.0,
                "carrier_price": 0.0,
                "error_message":
                    "Missing coordinates for pickup or dropoff address.",
                "warning_message": False,
            }
            _logger.info(
                "--- Exiting little_cab_rate_shipment (missing coordinates) ---")
            _logger.info(result)
            return result

        response = little_api.get_price_estimation(
            pickup_details, dropoff_details, mobile)

        if response and "estimates" in response:
            vehicle_type = self.little_cab_vehicle_type
            if not vehicle_type:
                return {
                    "success": False, "price": 0.0, "carrier_price": 0.0,
                    "error_message": _(
                        "Please set a 'Vehicle Type' on the Little Cab "
                        "shipping method (e.g., PARCELS)."),
                    "warning_message": False,
                }

            estimate_data = next(
                (item for item in response["estimates"]
                 if item["vehicle"] == vehicle_type), None)

            if not estimate_data:
                available_types = ", ".join(
                    [e["vehicle"] for e in response.get("estimates", [])])
                error_msg = _(
                    "The requested vehicle type '%s' is not available for "
                    "this route. Available types: %s",
                    vehicle_type, available_types)
                return {"success": False, "price": 0.0,
                        "carrier_price": 0.0, "error_message": error_msg}

            # The 'estimate' is a string like "270 - 285".
            # We'll take the first number.
            try:
                price_str = estimate_data.get("estimate", "0").split(" - ")[0]
                price = float(price_str)
            except (ValueError, IndexError):
                price = 0.0

            if price == 0.0:
                return {"success": False, "price": 0.0, "carrier_price": 0.0,
                        "error_message": _(
                            "Could not determine a valid price from the API "
                            "response.")}

            # Apply margins and check for free shipping
            carrier_price = self.with_context(
                order=order)._apply_margins(price)

            if self.free_over and order.amount_untaxed >= self.amount:
                result = {
                    'success': True,
                    'price': 0.0,
                    'carrier_price': carrier_price,
                    'error_message': False,
                    'warning_message': _(
                        'The shipping is free since the order amount exceeds '
                        '%.2f.', self.amount),
                }
                _logger.info(
                    "--- Exiting little_cab_rate_shipment (free shipping) ---")
                _logger.info(result)
                return result

            result = {
                "success": True,
                "price": carrier_price,
                "carrier_price": carrier_price,
                "error_message": False,
                "warning_message": False,
            }
            _logger.info("--- Exiting little_cab_rate_shipment (success) ---")
            _logger.info(result)
            return result
        else:
            error_message = self._parse_little_error(
                response, _("Could not retrieve rate."))
            result = {
                "success": False,
                "price": 0.0,
                "carrier_price": 0.0,
                "error_message": error_message,
                "warning_message": False,
            }
            _logger.info(
                "--- Exiting little_cab_rate_shipment (API error) ---")
            _logger.info(result)
            return result

    def little_cab_send_shipping(self, pickings):
        results = []
        for picking in pickings:
            little_api = self._get_little_cab_api()
            order = picking.sale_id
            if not order:
                raise UserError("Sale Order is not linked to this picking.")

            # --- Determine Pickup Partner & Coordinates ---
            pickup_address = self._get_little_cab_pickup_partner(order=order, picking=picking)
            if not self._get_google_maps_coordinates(pickup_address):
                raise UserError(_("Pickup address '%s' is missing coordinates.") % pickup_address.name)
            pickup_latitude = pickup_address.partner_latitude
            pickup_longitude = pickup_address.partner_longitude

            # --- Determine Dropoff Partner & Coordinates ---
            dropoff_address = order.partner_shipping_id
            if not self._get_google_maps_coordinates(dropoff_address):
                raise UserError(_("Dropoff address '%s' is missing coordinates. Please check the address.") % dropoff_address.name)
            dropoff_latitude = dropoff_address.partner_latitude
            dropoff_longitude = dropoff_address.partner_longitude

            # --- Create Trip ---
            response = little_api.create_trip(
                order,
                pickup_address,
                dropoff_address,
                {'latitude': pickup_latitude, 'longitude': pickup_longitude},
                {'latitude': dropoff_latitude, 'longitude': dropoff_longitude}
            )

            if response and response.get("tripId"):
                trip_id = response.get("tripId")
                driver_data = response.get("driver", {})
                car_data = response.get("car", {})
                pickup_eta_str = driver_data.get("time")

                # Extract driver information
                courier_name = driver_data.get("name", "")
                courier_phone = driver_data.get("mobile", "")
                courier_vehicle_model = car_data.get("model", "")
                courier_vehicle_plate = car_data.get("plate", "")
                courier_vehicle_color = car_data.get("color", "")

                pickup_eta_datetime = False
                if pickup_eta_str:
                    try:
                        pickup_eta_datetime = datetime.now(timezone.utc) + timedelta(minutes=float(pickup_eta_str))
                    except (ValueError, TypeError):
                        _logger.warning("Could not parse pickup ETA from Little Cab response: %s", pickup_eta_str)

                picking.carrier_tracking_ref = trip_id
                
                # Set initial workflow state and driver info - newly created trips are in ACCEPTED status
                picking.write({
                    'little_delivery_workflow_state': 'pending_courier',
                    'delivery_status': 'Booked Successfully',
                    'courier_name': courier_name,
                    'courier_phone': courier_phone,
                    'courier_vehicle_model': courier_vehicle_model,
                    'courier_license_plate': courier_vehicle_plate,
                    'courier_vehicle_color': courier_vehicle_color,
                })

                # Store delivery details using the correct field names from the model
                self.env['little.cab.delivery.record'].create({
                    'little_delivery_id': trip_id,
                    'delivery_status': 'Booked Successfully',
                    'pickup_eta': pickup_eta_datetime,
                    'pickup_name': order.warehouse_id.partner_id.display_name,
                    'dropoff_name': order.partner_shipping_id.display_name,
                    'delivery_fee': picking.carrier_price,
                    'currency_id': order.currency_id.id,
                    'picking_id': picking.id,
                    'courier_name': courier_name,
                    'courier_phone': courier_phone,
                    'courier_vehicle_model': courier_vehicle_model,
                    'courier_license_plate': courier_vehicle_plate,
                    'courier_vehicle_color': courier_vehicle_color,
                })

                # Post creation message to chatter
                eta_info = ""
                if pickup_eta_datetime:
                    eta_info = (
                        f"<br/>Estimated Pickup: "
                        f"<strong>{pickup_eta_datetime.strftime('%Y-%m-%d %H:%M')}</strong>"
                    )
                
                # Build driver info for chatter
                driver_info = ""
                if courier_name:
                    driver_info = f"<br/>Driver: <strong>{courier_name}</strong>"
                    if courier_phone:
                        driver_info += f" ({courier_phone})"
                    if courier_vehicle_model:
                        driver_info += f"<br/>Vehicle: {courier_vehicle_model}"
                        if courier_vehicle_plate:
                            driver_info += f" ({courier_vehicle_plate})"
                        if courier_vehicle_color:
                            driver_info += f" - {courier_vehicle_color}"
                
                message_body = Markup(
                    "<strong>Little Cab Delivery Created</strong><br/>"
                    f"Trip ID: <code>{trip_id}</code><br/>"
                    f"Pickup: {order.warehouse_id.partner_id.display_name}<br/>"
                    f"Dropoff: {order.partner_shipping_id.display_name}<br/>"
                    f"Delivery Fee: {picking.carrier_price} {order.currency_id.name}"
                    f"{eta_info}"
                    f"{driver_info}<br/>"
                    f"Created by: {self.env.user.name}"
                )
                
                picking.message_post(
                    body=message_body,
                    subject="Little Cab Delivery Requested",
                    message_type='notification',
                    subtype_xmlid='mail.mt_note',
                )

                results.append({
                    "exact_price": picking.carrier_price,
                    "tracking_number": trip_id,
                })
            else:
                error_message = self._parse_little_error(
                    response, _("Failed to create Little Cab delivery."))
                if response:
                    _logger.error(
                        "Full Little Cab API response on failure: %s",
                        json.dumps(response))
                raise UserError(error_message)
        return results

    def little_cab_get_tracking_link(self, picking):
        # Little Cab API docs don't specify a user-facing tracking link.
        # This can be a link to the delivery record in Odoo for internal
        # tracking.
        record = self.env['little.cab.delivery.record'].search(
            [('picking_id', '=', picking.id)], limit=1)
        if record:
            base_url = self.env['ir.config_parameter'].sudo().get_param(
                'web.base.url')
            return (f"{base_url}/web#id={record.id}&"
                    f"model=little.cab.delivery.record&view_type=form")
        return False

    def cancel_shipment(self, pickings):
        """
        Override the standard cancel_shipment method to handle Little Cab deliveries.
        This method is called by the Cancel Delivery button and must return a list.
        """
        self.ensure_one()
        
        # If this is a Little Cab delivery, handle it specifically
        if self.delivery_type == 'little_cab':
            res = []
            for picking in pickings:
                try:
                    self.little_cab_cancel_shipment(picking)
                    res.append({
                        'exact_price': 0.0,
                        'tracking_number': False
                    })
                except UserError:
                    # Re-raise UserError to show the error message to the user
                    raise
                except Exception as e:
                    _logger.error(f"Unexpected error canceling Little Cab shipment for {picking.name}: {e}")
                    raise UserError(_(
                        "Failed to cancel Little Cab delivery for %(picking)s: %(error)s",
                        picking=picking.name,
                        error=str(e)
                    ))
            return res
        else:
            # For other delivery types, call the parent method
            return super().cancel_shipment(pickings)

    def little_cab_cancel_shipment(self, picking):
        self.ensure_one()

        if picking.carrier_tracking_ref:
            trip_id_to_cancel = picking.carrier_tracking_ref
            little_api = self._get_little_cab_api()

            # 1. Check current status first
            status_response = little_api.get_trip_status(trip_id_to_cancel)
            current_status = None
            if status_response and not status_response.get("message"):
                status_data = status_response.get("status")
                if isinstance(status_data, dict):
                    current_status = status_data.get('tripStatus')
                elif isinstance(status_data, str):
                    current_status = status_data
                
                # Normalize status: strip whitespace and convert to uppercase
                if current_status:
                    current_status = current_status.strip().upper()

            _logger.info("Current Little Cab trip status for %s is '%s' (raw response: %s)", 
                         trip_id_to_cancel, current_status, status_response)

            # 2. Handle non-cancelable states gracefully
            if current_status in ['ENDED', 'CANCELLED', 'CANCELED']:
                _logger.info("Attempted to cancel a trip that was already in status '%s'. Syncing status instead.", current_status)
                self.little_cab_get_shipment_status(picking)
                return True

            # Check if trip has started (STARTED status) - cannot be canceled
            if current_status == 'STARTED':
                raise UserError(_(
                    "This delivery cannot be canceled because it has already been started. "
                    "The driver is currently en route. Current status: '%(status)s'.",
                    status=current_status
                ))

            # Raise an error for other invalid statuses that are not cancelable
            # According to Little Cab API, only ACCEPTED and ARRIVED can be canceled
            if current_status and current_status not in ['ACCEPTED', 'ARRIVED']:
                raise UserError(_(
                    "This delivery cannot be canceled. Its current status is '%(status)s'. "
                    "Only deliveries with status 'ACCEPTED' or 'ARRIVED' can be canceled.",
                    status=current_status
                ))

            # 3. If the status is valid or unknown, proceed with cancellation attempt
            response = little_api.cancel_trip(
                trip_id_to_cancel, reason="Cancelled from Odoo")

            # 4. Process the cancellation response
            if response and response.get("tripId"):
                _logger.info("Successfully cancelled Little Cab trip %s", trip_id_to_cancel)
                picking.carrier_tracking_ref = False
                picking.write({
                    'little_delivery_workflow_state': 'canceled_merchant',
                    'delivery_status': 'Canceled by Merchant'
                })
                delivery_record = self.env['little.cab.delivery.record'].search(
                    [('little_delivery_id', '=', trip_id_to_cancel)])
                if delivery_record:
                    delivery_record.write({'delivery_status': 'CANCELED'})
                
                # Post message to chatter
                message_body = Markup(
                    "<strong>Little Cab Delivery Canceled</strong><br/>"
                    f"Trip ID: <code>{trip_id_to_cancel}</code><br/>"
                    f"Previous Status: <strong>{current_status or 'Unknown'}</strong><br/>"
                    f"Canceled by: {self.env.user.name}<br/>"
                    "Reason: Canceled from Odoo"
                )
                
                picking.message_post(
                    body=message_body,
                    subject="Little Cab Delivery Canceled",
                    message_type='notification',
                    subtype_xmlid='mail.mt_note',
                )
            elif response and response.get("message"):
                # Handle cases where cancellation fails with a specific message
                error_message = self._parse_little_error(
                    response, "Unknown API Error during cancellation.")
                _logger.error(
                    "Little Cab API rejected cancellation for trip %s "
                    "with status '%s': %s",
                    trip_id_to_cancel, current_status, error_message)
                raise UserError(_(
                    "Failed to cancel delivery: %(error)s\n\n"
                    "Current trip status: %(status)s\n"
                    "Trip ID: %(trip_id)s",
                    error=error_message,
                    status=current_status or 'Unknown',
                    trip_id=trip_id_to_cancel
                ))
            else:
                _logger.error("Unrecognized response from Little Cab cancel API: %s", response)
                raise UserError(_("Could not cancel delivery. The API returned an unrecognized response."))
        return True

    def little_cab_get_shipment_status(self, picking):
        """
        Manually fetch the latest status for a Little Cab delivery from the API.
        """
        self.ensure_one()

        trip_id = picking.carrier_tracking_ref
        if not trip_id:
            raise UserError(_("This picking does not have a Little Cab tracking "
                            "reference to update."))

        api = self._get_little_cab_api()
        
        try:
            response = api.get_trip_status(trip_id)
        except UserError as e:
            # Check if this is a "Trip Not found" error
            error_msg = str(e)
            if 'Trip Not found' in error_msg or 'Trip not found' in error_msg:
                _logger.warning(
                    "Trip %s not found in Little Cab system. "
                    "This usually means the trip was cancelled by the rider. "
                    "Clearing tracking reference.", trip_id
                )
                # Clear tracking and mark as canceled
                picking.write({
                    'carrier_tracking_ref': False,
                    'little_delivery_workflow_state': 'canceled_little',
                    'delivery_status': 'Cancelled (Trip Not Found - '
                                      'Likely cancelled by rider)',
                })
                # Post message to chatter
                message_body = Markup(
                    "<strong>Little Cab Trip Not Found</strong><br/>"
                    f"Trip ID: <code>{trip_id}</code><br/>"
                    "Status: <strong>Trip not found in Little Cab system"
                    "</strong><br/>"
                    "This usually means the trip was cancelled by the rider.<br/>"
                    "The tracking reference has been cleared. You can now "
                    "create a new delivery request."
                )
                picking.message_post(
                    body=message_body,
                    subject="Little Cab Trip Not Found",
                    message_type='notification',
                    subtype_xmlid='mail.mt_note',
                )
                return True
            else:
                # Re-raise other errors
                raise

        # A successful response has a 'tripId'; error response has 'message'.
        if not response or 'tripId' not in response:
            error_message = self._parse_little_error(
                response, _("Failed to fetch Little Cab delivery details."))
            raise UserError(error_message)

        # The details are the entire response object.
        details = response

        delivery_record = self.env['little.cab.delivery.record'].search([('little_delivery_id', '=', trip_id)], limit=1)
        if delivery_record:
            delivery_record._populate_from_little_details(details)

        # Use the webhook controller's mapping logic to update the picking
        controller = LittleCarrierController()
        if controller:
            # Extract trip status from the response
            # The API returns tripStatus directly (e.g., "STARTED", "CANCELLED")
            trip_status = details.get('tripStatus')
            
            # Reconstruct the webhook data structure for the mapping functions
            webhook_data = {
                'tripStatus': trip_status,
                'Message': details.get('cancellation_reason') or ''
            }
            mapped_status = controller._map_little_status_to_odoo(webhook_data)
            workflow_state = controller._map_little_status_to_workflow_state(trip_status)

            update_vals = {'delivery_status': mapped_status}
            if workflow_state:
                update_vals['little_delivery_workflow_state'] = workflow_state

            # Backfill details from the delivery record to the picking
            if delivery_record:
                update_vals.update({
                    'courier_name': delivery_record.courier_name,
                    'courier_phone': delivery_record.courier_phone,
                    'courier_vehicle_type': delivery_record.courier_vehicle_type,
                    'courier_vehicle_make': delivery_record.courier_vehicle_make,
                    'courier_vehicle_model': delivery_record.courier_vehicle_model,
                    'courier_vehicle_color': delivery_record.courier_vehicle_color,
                    'courier_license_plate': delivery_record.courier_license_plate,
                    'external_delivery_id': delivery_record.little_delivery_id,
                    'delivery_id': delivery_record.little_delivery_id,
                })

            picking.with_context(tracking_disable=True).write(update_vals)
            
            # Build courier info if available
            courier_info = ""
            if delivery_record and delivery_record.courier_name:
                courier_info = (
                    f"Courier: <strong>{delivery_record.courier_name}</strong>"
                )
                if delivery_record.courier_phone:
                    courier_info += f" ({delivery_record.courier_phone})"
                courier_info += "<br/>"
            
            # Build OTP info if available
            otp_info = ""
            metrics = details.get('metrics', {})
            otp = metrics.get('otp', {}) if isinstance(metrics, dict) else {}
            if otp and isinstance(otp, dict):
                otp_parts = []
                if otp.get('parking'):
                    otp_parts.append(f"Parking: <strong>{otp['parking']}</strong>")
                if otp.get('startTrip'):
                    otp_parts.append(f"Start Trip: <strong>{otp['startTrip']}</strong>")
                if otp.get('endTrip'):
                    otp_parts.append(f"End Trip: <strong>{otp['endTrip']}</strong>")
                if otp_parts:
                    otp_info = "<br/>OTP Codes:<br/>" + "<br/>".join(otp_parts) + "<br/>"
            
            # Post detailed message to chatter
            message_body = Markup(
                "<strong>Little Cab Status Updated</strong><br/>"
                f"Trip ID: <code>{trip_id}</code><br/>"
                f"Status: <strong>{mapped_status}</strong><br/>"
                f"{courier_info}"
                f"{otp_info}"
                f"Updated by: {self.env.user.name}"
            )
            
            picking.message_post(
                body=message_body,
                subject="Little Cab Status Update",
                message_type='notification',
                subtype_xmlid='mail.mt_note',
            )
            
            # --- Update Ecwid Fulfillment Status ---
            # Update the sale order's Ecwid fulfillment status after status update
            if picking.sale_id and workflow_state:
                ecwid_status = controller._map_little_workflow_to_ecwid_fulfillment(workflow_state)
                if ecwid_status:
                    picking.sale_id.with_context(tracking_disable=True).write({
                        'ecwid_fulfillment_status': ecwid_status
                    })
                    _logger.info(
                        f"Successfully updated Sale Order '{picking.sale_id.name}' "
                        f"ecwid_fulfillment_status to '{ecwid_status}'.")
        else:
            _logger.warning("Could not get Little Carrier webhook controller instance to map statuses.")

        return True

    def _get_ecwid_little_cab_quote(self, ecwid_shipping_address):
        """
        Calculates a Little Cab shipping estimate for an Ecwid webhook request.

        This method orchestrates the process of:
        1.  Determining pickup and dropoff addresses.
        2.  Geocoding both addresses to get latitude/longitude using Google Maps.
        3.  Calling the Little Cab API to get a price estimation.
        4.  Parsing the API response to find the correct price for the configured vehicle.

        :param dict ecwid_shipping_address: The shippingAddress dictionary from the Ecwid webhook payload.
        :return: A dictionary containing either the quote details or an error message.
                 e.g., {'success': True, 'price': 200.0, 'duration_string': '15-20 Mins'}
                 or   {'success': False, 'error_message': '...'}
        """
        self.ensure_one()

        _logger.info("--- Little Cab Ecwid Quote Start ---")
        _logger.info("Incoming Ecwid Address Payload: %s", json.dumps(ecwid_shipping_address, indent=2))

        # 1. Get pickup address from Odoo configuration
        pickup_address = self.little_cab_pickup_address or self.company_id.partner_id

        if not pickup_address:
            _logger.error("Ecwid Quote: No default pickup address configured for Little Cab carrier.")
            return {'success': False, 'error_message': "No default pickup address configured for Little Cab."}

        # 2. Get dropoff address from Ecwid data and create a temporary partner
        if not ecwid_shipping_address:
            return {'success': False, 'error_message': "No shipping address provided by Ecwid."}

        Partner = self.env['res.partner']
        country_id = self.env['res.country'].search([('code', '=', ecwid_shipping_address.get('countryCode'))], limit=1)
        state_id = self.env['res.country.state'].search([('code', '=', ecwid_shipping_address.get('stateOrProvinceCode')), ('country_id', '=', country_id.id)], limit=1)

        dropoff_partner = Partner.new({
            'street': ecwid_shipping_address.get('street'),
            'city': ecwid_shipping_address.get('city'),
            'zip': ecwid_shipping_address.get('postalCode'),
            'country_id': country_id.id,
            'state_id': state_id.id,
            'name': 'Ecwid Customer (Temporary)'
        })

        # Use the pickup phone as a fallback if the customer's is missing.
        mobile = ecwid_shipping_address.get('phone')
        if not mobile:
            _logger.warning("Customer phone number is missing from Ecwid data. Falling back to pickup address phone.")
            mobile = pickup_address.phone
            if not mobile:
                _logger.error("Both customer and pickup address phone numbers are missing. Cannot get Little Cab quote.")
                return {'success': False, 'error_message': "A phone number is required for a shipping quote."}

        # 3. Geocode both addresses
        if not self._get_google_maps_coordinates(pickup_address):
            _logger.error("Could not determine coordinates for the pickup address.")
            return {'success': False, 'error_message': "Could not determine coordinates for the pickup address."}

        if not self._get_google_maps_coordinates(dropoff_partner):
            _logger.error("Could not determine coordinates for the customer's address. Please ensure the address is complete.")
            return {'success': False, 'error_message': "Could not determine coordinates for the customer's address. Please ensure the address is complete."}

        pickup_address.invalidate_recordset()

        pickup_details = {
            "latitude": pickup_address.partner_latitude,
            "longitude": pickup_address.partner_longitude,
        }
        dropoff_details = {
            "latitude": dropoff_partner.partner_latitude,
            "longitude": dropoff_partner.partner_longitude,
        }

        # 4. Call Little Cab API for price estimation
        little_api = self._get_little_cab_api()
        response = little_api.get_price_estimation(
            pickup_details, dropoff_details, mobile)

        # 5. Parse the API result
        if response and "estimates" in response:
            vehicle_type = self.little_cab_vehicle_type
            if not vehicle_type:
                _logger.error("Vehicle type is not set on the Little Cab shipping method.")
                return {'success': False, 'error_message': "Please set a 'Vehicle Type' on the Little Cab shipping method."}

            # Case-insensitive search for the configured vehicle type
            estimate_data = next(
                (item for item in response["estimates"]
                 if item["vehicle"].upper() == vehicle_type.upper()), None)

            if not estimate_data:
                available_types = ", ".join([e["vehicle"] for e in response.get("estimates", [])])
                error_msg = f"The requested vehicle type '{vehicle_type}' is not available for this route. Available types: {available_types}"
                _logger.warning(error_msg)
                return {'success': False, 'error_message': error_msg}

            try:
                # The 'estimate' is a string like "270 - 285". We take the first number.
                price_str = estimate_data.get("estimate", "0").split(" - ")[0]
                price = float(price_str)
            except (ValueError, IndexError):
                _logger.warning("Could not parse price from estimate string: %s", estimate_data.get("estimate"))
                price = 0.0

            if price == 0.0:
                return {'success': False, 'error_message': "Could not determine a valid price from the API response."}

            return {
                "success": True,
                "price": price,
                "duration_string": estimate_data.get('duration', 'N/A')
            }
        else:
            error_message = self._parse_little_error(
                response, "Could not retrieve rate from Little Cab API.")
            return {'success': False, 'error_message': error_message}