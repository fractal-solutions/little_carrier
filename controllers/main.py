# -*- coding: utf-8 -*-
import base64
import json
import logging
import secrets
from markupsafe import Markup
from odoo import http
from odoo.http import request, Response

_logger = logging.getLogger(__name__)


class LittleCarrierController(http.Controller):

    def _map_little_status_to_odoo(self, data):
        """Maps Little Cab's trip status to a human-readable Odoo status string."""
        status = data.get('tripStatus')

        # Handle cases where the status itself is a nested dictionary
        if isinstance(status, dict):
            status = status.get('tripStatus')
        
        # Normalize status: strip whitespace and convert to uppercase
        if status:
            status = status.strip().upper()

        if status == 'ARRIVED':
            return "Driver has arrived at pickup"
        elif status == 'STARTED':
            return "In transit to dropoff"
        elif status == 'ENDED':
            return "Delivered"
        elif status == 'RATED':
            return "Delivered (Rated)"
        elif status in ['CANCELLED', 'CANCELED']:  # Handle both spellings
            reason = data.get('Message', '').strip().lstrip(';')
            if reason:
                return f"Cancelled ({reason})"
            return "Cancelled"
        elif status == 'PARTIAL-DELIVERY':
            dropoff_num = data.get('DropOffNumber')
            if dropoff_num:
                return f"Partial Delivery (Stop #{dropoff_num} complete)"
            return "Partial Delivery Complete"

        return status.replace('_', ' ').title() if status else 'Unknown Status'

    def _map_little_status_to_workflow_state(self, status):
        """Maps Little Cab's trip status to the Odoo workflow state.
        
        Note: ACCEPTED and RATED statuses come from get_trip_status API,
        not from webhooks. Webhooks only send: ARRIVED, STARTED, ENDED,
        CANCELLED, and PARTIAL-DELIVERY.
        """
        # Normalize status: strip whitespace and convert to uppercase
        if status:
            status = status.strip().upper()
        
        if status == 'ACCEPTED':
            return 'pending_courier'  # From API only, not webhooks
        if status == 'ARRIVED':
            return 'courier_pickup_imminent'
        elif status == 'STARTED':
            return 'courier_dropoff_en_route'
        elif status == 'ENDED':
            return 'delivered'
        elif status == 'RATED':
            return 'delivered'  # Trip completed and rated by driver
        elif status in ['CANCELLED', 'CANCELED']:  # Handle both spellings
            return 'canceled_little'
        elif status == 'PARTIAL-DELIVERY':
            return 'courier_dropoff_en_route' # Stays in transit for partials
        return False # Return False for unknown statuses

    @http.route('/api/little_carrier/webhook', type='http', auth='public', methods=['POST'], csrf=False)
    def little_carrier_webhook(self, **kwargs):
        """
        Webhook to receive trip status updates from Little Cab.
        
        Official Callback Structure:
        {
            "tripId": "0A9EE12B-...",
            "tripStatus": "CANCELLED",  # ARRIVED, STARTED, ENDED, CANCELLED, PARTIAL-DELIVERY
            "time": "29 Feb 2024 12:27:24",
            "departmentID": "63088819366c8",
            "departmentName": "Parcel Test",
            "Message": ";Customer never showed up;",  # Only for CANCELLED
            "DropOffNumber": 1  # Only for PARTIAL-DELIVERY
        }
        """
        _logger.info("--- Little Cab Webhook Entry Point ---")
        try:
            data = json.loads(request.httprequest.data.decode('utf-8'))
            _logger.info("Webhook Payload Received: %s", json.dumps(data, indent=2))

            trip_id = data.get('tripId')
            trip_status = data.get('tripStatus')

            if not trip_id or not trip_status:
                _logger.warning("Webhook Aborted: Missing tripId or tripStatus.")
                return request.make_response(json.dumps({'status': 'error', 'message': 'Missing tripId or tripStatus'}), headers={'Content-Type': 'application/json'})

            # Extract all official callback fields for logging
            webhook_time = data.get('time', 'Not provided')
            department_id = data.get('departmentID', 'Not provided')
            department_name = data.get('departmentName', 'Not provided')
            
            _logger.info(
                "Processing Webhook for Trip ID: %s, Status: %s, Time: %s, "
                "Department: %s (%s)", 
                trip_id, trip_status, webhook_time, department_name, department_id
            )

            # NOTE: The delivery record is where we store details, but the picking is the core document.
            delivery_record = request.env['little.cab.delivery.record'].sudo().search(
                [('little_delivery_id', '=', trip_id)], limit=1)
            
            # Fallback: If no delivery record found, search picking directly
            picking = None
            if delivery_record and delivery_record.picking_id:
                picking = delivery_record.picking_id
            else:
                # Try to find picking by carrier_tracking_ref directly
                picking = request.env['stock.picking'].sudo().search([
                    ('carrier_tracking_ref', '=', trip_id),
                    ('delivery_type', '=', 'little_cab')
                ], limit=1)
                
                if not picking:
                    _logger.warning(
                        "Webhook Logic: Could not find delivery record OR picking "
                        "for Trip ID: %s. This trip may not be in Odoo.", trip_id
                    )
                else:
                    _logger.info(
                        "Webhook Logic: No delivery record found, but found Picking %s "
                        "by carrier_tracking_ref", picking.name
                    )
            
            if picking:
                _logger.info("Webhook Logic: Processing webhook for Picking %s.", picking.name)

                # --- Status Guard ---
                # If the picking is already in a terminal state, ignore stale webhooks.
                terminal_states = ['delivered', 'canceled_little', 'canceled_merchant', 'returned']
                if picking.little_delivery_workflow_state in terminal_states:
                    _logger.info(
                        "Webhook Ignored: Picking %s is already in a terminal state ('%s'). "
                        "Ignoring stale update with status '%s'.",
                        picking.name, picking.little_delivery_workflow_state, trip_status
                    )
                    return request.make_response(json.dumps({'status': 'success', 'message': 'Stale webhook ignored'}), headers={'Content-Type': 'application/json'})

                # Map the raw status to a user-friendly status
                mapped_status = self._map_little_status_to_odoo(data)

                
                # Map the raw status to a workflow state
                workflow_state = self._map_little_status_to_workflow_state(trip_status)

                update_vals = {'delivery_status': mapped_status}
                if workflow_state:
                    update_vals['little_delivery_workflow_state'] = workflow_state
                
                _logger.info("Preparing to write the following values to Picking %s: %s", picking.name, update_vals)

                # Update both the delivery record (if exists) and the picking record
                if delivery_record:
                    delivery_record.write({'delivery_status': mapped_status})
                picking.with_context(tracking_disable=True).write(update_vals)
                
                _logger.info("Successfully wrote updates to Picking %s.", picking.name)

                # Post a detailed message to the chatter
                # Extract additional info from webhook callback
                webhook_time = data.get('time', '')
                department_name = data.get('departmentName', '')
                department_id = data.get('departmentID', '')
                
                # Build message parts
                message_parts = [
                    "<strong>Little Cab Status Update (Webhook)</strong>",
                    f"Trip ID: <code>{trip_id}</code>",
                    f"Status: <strong>{mapped_status}</strong>",
                ]
                
                if webhook_time:
                    message_parts.append(f"Webhook Time: {webhook_time}")
                
                if department_name:
                    message_parts.append(f"Department: {department_name}")
                
                # For PARTIAL-DELIVERY, show which stop was completed
                if trip_status == 'PARTIAL-DELIVERY':
                    dropoff_num = data.get('DropOffNumber')
                    if dropoff_num:
                        message_parts.append(
                            f"<strong>Stop #{dropoff_num} completed</strong>"
                        )
                
                # For CANCELLED, show the reason prominently
                if trip_status in ['CANCELLED', 'CANCELED']:
                    cancel_reason = data.get('Message', '').strip().lstrip(';').rstrip(';')
                    if cancel_reason:
                        message_parts.append(
                            f"<strong>Reason:</strong> {cancel_reason}"
                        )
                
                chatter_message = Markup("<br/>".join(message_parts))
                picking.message_post(
                    body=chatter_message,
                    subject="Little Cab Update",
                    message_type='notification',
                    subtype_xmlid='mail.mt_note',
                )
                _logger.info("Posted chatter message to Picking %s.", picking.name)

                # --- Update Ecwid ---
                # After successfully updating Odoo, update the sale order's
                # Ecwid fulfillment status. Another process will sync this to Ecwid.
                if picking.sale_id:
                    ecwid_status = self._map_little_workflow_to_ecwid_fulfillment(workflow_state)
                    if ecwid_status:
                        picking.sale_id.with_context(tracking_disable=True).write({
                            'ecwid_fulfillment_status': ecwid_status
                        })
                        _logger.info(
                            f"Successfully updated Sale Order '{picking.sale_id.name}' "
                            f"ecwid_fulfillment_status to '{ecwid_status}'.")

        except Exception as e:
            _logger.exception("CRITICAL ERROR processing Little Cab webhook: %s", e)
            return request.make_response(json.dumps({'status': 'error', 'message': str(e)}), headers={'Content-Type': 'application/json'})

        _logger.info("--- Little Cab Webhook Processed Successfully ---")
        return request.make_response(json.dumps({'status': 'success'}), headers={'Content-Type': 'application/json'})

    def _map_little_workflow_to_ecwid_fulfillment(self, workflow_state):
        """Maps the internal Odoo workflow state to an Ecwid fulfillment status."""
        if workflow_state == 'pending_courier':
            return 'AWAITING_PROCESSING'
        elif workflow_state in ['courier_pickup_imminent', 'courier_dropoff_en_route']:
            return 'OUT_FOR_DELIVERY'
        elif workflow_state == 'delivered':
            return 'DELIVERED'
        elif workflow_state in ['canceled_little', 'canceled_merchant']:
            return 'WILL_NOT_DELIVER'
        return False


class EcwidLittleCabController(http.Controller):
    """
    Controller to handle webhook requests from Ecwid for Little Cab shipping quotes.
    """

    @http.route('/api/little_cab/quote', type='http', auth='public', methods=['POST'], csrf=False)
    def handle_ecwid_shipping_webhook(self):
        """
        Handles incoming POST requests from Ecwid for shipping rate calculation.

        This endpoint finds the configured Little Cab carrier, calls a method to
        calculate the shipping rate, and returns the quote in the format
        expected by Ecwid. It includes a fallback option if a quote cannot be
        retrieved.
        """
        _logger.info("Received Ecwid shipping webhook request for Little Cab.")

        try:
            data = json.loads(request.httprequest.data.decode('utf-8'))
            _logger.info("Ecwid webhook payload for Little Cab: %s", json.dumps(data, indent=2))

            # --- Start: Ecwid Address Validation in Controller ---
            cart_data = data.get('cart', {})
            shipping_address_ecwid = cart_data.get('shippingAddress', {})

            if not shipping_address_ecwid:
                _logger.info("Ecwid Quote: No shipping address provided. Returning empty options.")
                return Response(json.dumps({"shippingOptions": []}), headers={'Content-Type': 'application/json'}, status=200)

            required_fields = ['street', 'city']
            missing_fields = [f for f in required_fields if not shipping_address_ecwid.get(f)]

            if missing_fields:
                _logger.info(
                    "Ecwid Quote: Address is incomplete in controller. Missing: %s. Returning empty options.",
                    ', '.join(missing_fields)
                )
                return Response(json.dumps({"shippingOptions": []}), headers={'Content-Type': 'application/json'}, status=200)
            # --- End: Ecwid Address Validation in Controller ---

            little_carrier = request.env['delivery.carrier'].sudo().search([('delivery_type', '=', 'little_cab')], limit=1)

            if not little_carrier:
                error_message = "Little Cab delivery carrier is not configured in Odoo."
                _logger.warning(error_message)
                return Response(
                    json.dumps({"error": {"message": error_message}}),
                    headers={'Content-Type': 'application/json'},
                    status=400
                )

            quote_result = little_carrier._get_ecwid_little_cab_quote(
                shipping_address_ecwid
            )

            response_payload = {}
            status_code = 200

            if not quote_result.get('success'):
                _logger.info("Little Cab quote failed. Reason: %s", quote_result.get('error_message'))
                response_payload = {"shippingOptions": []}
            else:
                _logger.info("Successfully generated Little Cab quote: %s", quote_result)
                response_payload = {
                    "shippingOptions": [{
                        "rate": quote_result['price'],
                        "description": f"""Estimated delivery time: {quote_result.get('duration_string', 'N/A')}""",
                        "transitDays": "1",
                        "title": "Little Cab Delivery Fee",
                        }
                    ]
                }

            return Response(
                json.dumps(response_payload),
                headers={'Content-Type': 'application/json'},
                status=status_code
            )

        except json.JSONDecodeError:
            _logger.exception("Invalid JSON data received in Ecwid webhook for Little Cab")
            return Response(
                json.dumps({'error': {'message': 'Invalid JSON data in request.'}}),
                headers={'Content-Type': 'application/json'},
                status=400
            )
        except Exception as e:
            _logger.exception("Error processing Ecwid webhook request for Little Cab")
            return Response(
                json.dumps({'error': {'message': f'An internal server error occurred: {str(e)}'}}),
                headers={'Content-Type': 'application/json'},
                status=500
            )


class ShopifyLittleCabController(http.Controller):
    """
    Controller to handle Shopify CarrierService requests for Little Cab shipping quotes.

    Shopify sends a POST request containing a `rate` object. We respond with:
      {"rates": [{"service_name": "...", "service_code": "...", "total_price": "1234", "currency": "KES"}]}

    Notes:
    - This endpoint intentionally does NOT use `type='json'` (jsonrpc). Shopify expects plain JSON.
    - Optional Basic Auth can be enabled via system parameters:
        - little_carrier.shopify_rates_basic_user
        - little_carrier.shopify_rates_basic_password
    """

    def _check_basic_auth(self):
        ICP = request.env['ir.config_parameter'].sudo()
        expected_user = (ICP.get_param('little_carrier.shopify_rates_basic_user') or '').strip()
        expected_pass = (ICP.get_param('little_carrier.shopify_rates_basic_password') or '').strip()
        if not expected_user or not expected_pass:
            return True

        auth_header = request.httprequest.headers.get('Authorization') or ''
        if not auth_header.startswith('Basic '):
            return False

        encoded = auth_header.split(' ', 1)[1].strip()
        try:
            decoded = base64.b64decode(encoded).decode('utf-8')
        except Exception:
            return False

        if ':' not in decoded:
            return False
        username, password = decoded.split(':', 1)
        return secrets.compare_digest(username, expected_user) and secrets.compare_digest(password, expected_pass)

    def _shopify_destination_to_ecwid_address(self, destination):
        destination = destination or {}
        street = destination.get('address1') or destination.get('address') or ''
        city = destination.get('city') or ''
        postal_code = destination.get('postal_code') or destination.get('zip') or destination.get('postalCode') or ''
        country_code = destination.get('country_code') or destination.get('countryCode') or ''
        province_code = destination.get('province_code') or destination.get('stateOrProvinceCode') or ''
        phone = destination.get('phone') or ''

        return {
            'street': street,
            'city': city,
            'postalCode': postal_code,
            'countryCode': country_code,
            'stateOrProvinceCode': province_code,
            'phone': phone,
        }

    def _to_minor_units(self, amount):
        try:
            return str(int(round(float(amount) * 100)))
        except Exception:
            return "0"

    @http.route('/api/shopify/little_cab/rates', type='http', auth='public', methods=['POST'], csrf=False)
    def handle_shopify_carrier_service(self, **kwargs):
        _logger.info("Received Shopify CarrierService request for Little Cab rates.")

        if not self._check_basic_auth():
            _logger.warning("Shopify rates request rejected: Basic Auth failed.")
            return Response(
                json.dumps({'error': {'message': 'Unauthorized'}}),
                headers={'Content-Type': 'application/json'},
                status=401
            )

        try:
            data = json.loads(request.httprequest.data.decode('utf-8') or '{}')
            _logger.info("Shopify rates payload: %s", json.dumps(data, indent=2))

            rate = data.get('rate') or data.get('rates') or {}
            destination = rate.get('destination') or data.get('destination') or {}

            ecwid_address = self._shopify_destination_to_ecwid_address(destination)
            if not ecwid_address.get('street') or not ecwid_address.get('city'):
                _logger.info("Shopify rates: destination incomplete. Returning empty rates.")
                return Response(json.dumps({"rates": []}), headers={'Content-Type': 'application/json'}, status=200)

            # --- Free Delivery for Nairobi ---
            city = (ecwid_address.get('city') or '').lower().strip()
            line_items = rate.get('items') or rate.get('line_items') or data.get('') or rate.get('line_items') or data.get('items') or data.get('line_items') or []
            order_total = sum(
                float(item.get('price', 0)) * int(item.get('quantity', 1))
                for item in line_items
            )
            FREE_DELIVERY_THRESHOLD = 500000  # KSh 5000 in minor units (cents)
            qualifies_free_delivery = 'nairobi' in city and order_total >= FREE_DELIVERY_THRESHOLD
            _logger.info(
                "Free delivery check: city=%s, order_total=%s, qualifies=%s",
                city, order_total, qualifies_free_delivery
            )
            # --- End Free Delivery Check ---

            little_carrier = request.env['delivery.carrier'].sudo().search([('delivery_type', '=', 'little_cab')], limit=1)
            if not little_carrier:
                _logger.warning("Shopify rates: Little Cab delivery carrier not configured in Odoo.")
                return Response(json.dumps({"rates": []}), headers={'Content-Type': 'application/json'}, status=200)

            quote_result = little_carrier._get_ecwid_little_cab_quote(ecwid_address)
            currency = (rate.get('currency') or data.get('currency') or 'KES').strip() or 'KES'

            if not quote_result.get('success'):
                _logger.info("Shopify rates: quote failed (%s). Returning empty rates.", quote_result.get('error_message'))
                return Response(json.dumps({"rates": []}), headers={'Content-Type': 'application/json'}, status=200)

            price_minor = self._to_minor_units(quote_result.get('price', 0.0))
            description = f"Estimated delivery time: {quote_result.get('duration_string', 'N/A')}"

            rates = [{
                "service_name": "Little Cab Delivery Fee",
                "service_code": "LITTLE_CAB",
                "total_price": price_minor,
                "currency": currency,
                "description": description,
            }]

            if qualifies_free_delivery:
                rates.append({
                    "service_name": "Free Delivery via Little Cab (Nairobi Only)",
                    "service_code": "FREE_DELIVERY_NAIROBI_LITTLE",
                    "total_price": "0",
                    "currency": currency,
                    "description": "Free delivery via Little Cab for orders KSh5,000 and above within Nairobi.",
                })

            return Response(
                json.dumps({"rates": rates}),
                headers={'Content-Type': 'application/json'},
                status=200
            )

        except json.JSONDecodeError:
            _logger.exception("Shopify rates: invalid JSON received.")
            return Response(json.dumps({"rates": []}), headers={'Content-Type': 'application/json'}, status=200)
        except Exception as e:
            _logger.exception("Shopify rates: internal error: %s", e)
            return Response(json.dumps({"rates": []}), headers={'Content-Type': 'application/json'}, status=200)
