import json
from odoo import models, fields, api, _
from odoo.exceptions import UserError
import logging
from datetime import datetime, timezone

from .little_api import LittleApi


_logger = logging.getLogger(__name__)


def _parse_little_datetime(datetime_str):
    if not datetime_str:
        return False
    if datetime_str.endswith('Z'):
        datetime_str = datetime_str.replace('Z', '+00:00')
    try:
        dt_object = datetime.fromisoformat(datetime_str)        
        if dt_object.tzinfo is not None and dt_object.tzinfo.utcoffset(dt_object) is not None:
            dt_object = dt_object.astimezone(timezone.utc).replace(tzinfo=None)
        return dt_object
    except ValueError:
        _logger.warning("Could not parse Little Cab datetime string: %s", datetime_str)
        return False


class LittleCabDeliveryDetailsBase(models.AbstractModel):
    _name = 'little.cab.delivery.details.base'
    _description = 'Little Cab Delivery Details Base (Abstract)'

    little_delivery_id = fields.Char('Delivery ID', readonly=True, index=True, copy=False) 
    delivery_status = fields.Char('Delivery Status', readonly=True)
    tracking_url = fields.Char('Tracking URL', readonly=True)
    delivery_fee = fields.Float('Delivery Fee', readonly=True)
    currency_id = fields.Many2one('res.currency', string='Currency', readonly=True)
    created_at = fields.Datetime('Created At', readonly=True)
    updated_at = fields.Datetime('Last Updated', readonly=True)
    external_id = fields.Char('External Ref', readonly=True)
    sale_order_id = fields.Many2one(
        'sale.order',
        string='Sales Order',
        compute='_compute_sale_order_id',
        store=True,
        help="Click to navigate to the related sales order."
    )
    pickup_name = fields.Char('Pickup Name', readonly=True)
    pickup_phone = fields.Char('Pickup Phone', readonly=True)
    pickup_address_formatted = fields.Text('Pickup Address', readonly=True)
    pickup_notes = fields.Text('Pickup Notes', readonly=True)
    pickup_eta = fields.Datetime('Pickup ETA', readonly=True)
    pickup_deadline = fields.Datetime('Pickup Deadline', readonly=True)
    dropoff_name = fields.Char('Dropoff Name', readonly=True)
    dropoff_phone = fields.Char('Dropoff Phone', readonly=True)
    dropoff_address_formatted = fields.Text('Dropoff Address', readonly=True)
    dropoff_notes = fields.Text('Dropoff Notes', readonly=True)
    dropoff_eta = fields.Datetime('Dropoff ETA', readonly=True)
    dropoff_deadline = fields.Datetime('Dropoff Deadline', readonly=True)
    manifest_reference = fields.Char('Manifest Ref', readonly=True)
    manifest_description = fields.Text('Manifest Description', readonly=True)
    manifest_total_value = fields.Float('Manifest Value', readonly=True)
    courier_name = fields.Char('Courier Name', readonly=True)
    courier_phone = fields.Char('Courier Phone', readonly=True)
    courier_vehicle_type = fields.Char('Courier Vehicle Type', readonly=True)
    courier_vehicle_make = fields.Char('Courier Vehicle Make', readonly=True)
    courier_vehicle_model = fields.Char('Courier Vehicle Model', readonly=True)
    courier_vehicle_color = fields.Char('Courier Vehicle Color', readonly=True)
    courier_license_plate = fields.Char('Courier Vehicle Plate', readonly=True)
    external_delivery_id = fields.Char('External Delivery ID', readonly=True)
    raw_delivery_details = fields.Text('Raw Delivery Details (JSON)', readonly=True)

    @api.depends('external_id')
    def _compute_sale_order_id(self):
        for record in self:
            if record.external_id:
                sale_order = self.env['sale.order'].search([('name', '=', record.external_id)], limit=1)
                record.sale_order_id = sale_order.id
            # The picking_id field only exists on the delivery.record model, not the wizard.
            elif hasattr(record, 'picking_id') and record.picking_id:
                record.sale_order_id = record.picking_id.sale_id.id
            else:
                record.sale_order_id = False

    def _populate_from_little_details(self, details):
        """Populate the record fields from the Little Cab API response dictionary."""
        self.ensure_one()

        # Safely extract nested data, which can be dicts or strings from the API
        pickup = details.get('pickup_location') or details.get('pickUp')
        dropoff = details.get('dropoff_location') or details.get('dropOff')
        payment_info = details.get('payment')
        driver_info = details.get('driver')
        vehicle_info = details.get('vehicle')

        # Prioritize 'tripCost' as the source of truth for the fee. Fall back to payment amount.
        fee = details.get('tripCost')
        if fee is None and isinstance(payment_info, dict):
            fee = payment_info.get('amount')

        # Safely get currency
        currency_name = payment_info.get('currency') if isinstance(payment_info, dict) else None
        currency = self.env['res.currency'].search([('name', '=', currency_name)], limit=1)

        courier_name = False
        courier_phone = False
        if isinstance(driver_info, dict):
            courier_name = driver_info.get('name')
            # Little Cab API uses 'mobile' not 'phone'
            courier_phone = driver_info.get('mobile') or driver_info.get('phone')
        elif isinstance(driver_info, str):
            courier_name = driver_info

        # Extract the trip status - prioritize tripStatus (the status code) over status_description
        trip_status = details.get('tripStatus')
        if isinstance(trip_status, dict):
            trip_status = trip_status.get('tripStatus')
        # Fall back to status_description if tripStatus is not available
        if not trip_status:
            trip_status = details.get('status_description')
        
        update_vals = {
            'little_delivery_id': details.get('tripId') or details.get('trip_id'),
            'external_delivery_id': details.get('tripId') or details.get('trip_id'),
            'delivery_status': trip_status,
            'delivery_fee': fee,
            'currency_id': currency.id if currency else False,
            'created_at': _parse_little_datetime(details.get('created_at') or details.get('startedOn')),
            'updated_at': _parse_little_datetime(details.get('updated_at') or details.get('endedOn')),
            'external_id': details.get('notes'),
            'courier_name': courier_name,
            'courier_phone': courier_phone,
            'raw_delivery_details': json.dumps(details, indent=2, default=str),
        }

        if isinstance(vehicle_info, dict):
            vehicle_meta = vehicle_info.get('meta') or {}
            update_vals.update({
                'courier_vehicle_type': vehicle_info.get('type'),
                'courier_vehicle_make': vehicle_meta.get('make'),
                'courier_vehicle_model': vehicle_meta.get('model'),
                'courier_vehicle_color': vehicle_meta.get('color'),
                'courier_license_plate': vehicle_meta.get('licensePlate'),
            })

        self.write(update_vals)

        # --- Propagate to Picking Record ---
        # If this record is linked to a picking, update the picking as well
        # to ensure the data is visible and actionable directly on the transfer.

        LITTLE_STATUS_MAP = {
            'ACCEPTED': 'pending_courier',
            'ARRIVED': 'courier_pickup_imminent',
            'STARTED': 'courier_dropoff_en_route',
            'ENDED': 'delivered',
            'RATED': 'delivered',
            'CANCELLED': 'canceled_little',
            'CANCELED': 'canceled_little',  # Handle both spellings
            'PARTIAL-DELIVERY': 'courier_dropoff_en_route'
        }

        if hasattr(self, 'picking_id') and self.picking_id:
            # Normalize delivery status for mapping (strip and uppercase)
            delivery_status = update_vals.get('delivery_status')
            if delivery_status:
                delivery_status = delivery_status.strip().upper()
            
            workflow_state = LITTLE_STATUS_MAP.get(delivery_status)
            
            picking_vals = {
                'delivery_status': update_vals.get('delivery_status'),
                'courier_name': update_vals.get('courier_name'),
                'courier_phone': update_vals.get('courier_phone'),
                'external_delivery_id': update_vals.get('external_delivery_id'),
                'delivery_fee': update_vals.get('delivery_fee'),
                'delivery_id': update_vals.get('little_delivery_id'),
                'tracking_url': update_vals.get('tracking_url')
            }
            
            # Only set workflow state if we have a valid mapping
            if workflow_state:
                picking_vals['little_delivery_workflow_state'] = workflow_state
                _logger.info(
                    "Setting workflow state to '%s' for picking %s (delivery status: %s)",
                    workflow_state, self.picking_id.name, delivery_status
                )

            # Use a clean dictionary with no None values
            final_picking_vals = {k: v for k, v in picking_vals.items() if v is not None}
            if final_picking_vals:
                self.picking_id.write(final_picking_vals)
                _logger.info(
                    "Updated picking %s with values: %s",
                    self.picking_id.name, final_picking_vals
                )

        if isinstance(pickup, dict):
            pickup_details = pickup.get('actual') or pickup.get('initial')
            if isinstance(pickup_details, dict):
                self.write({
                    'pickup_name': pickup_details.get('name'),
                    'pickup_phone': pickup_details.get('phone'),
                    'pickup_address_formatted': pickup_details.get('address'),
                })

        if isinstance(dropoff, dict):
            dropoff_details = dropoff.get('actual') or dropoff.get('initial')
            if isinstance(dropoff_details, dict):
                self.write({
                    'dropoff_name': dropoff_details.get('name'),
                    'dropoff_phone': dropoff_details.get('phone') or dropoff_details.get('mobileNumber'),
                    'dropoff_address_formatted': dropoff_details.get('address'),
                })


class LittleCabManifestItem(models.Model):
    _name = 'little.cab.manifest.item'
    _description = 'Little Cab Delivery Manifest Item'

    parent_id = fields.Reference(
        selection=[
            ('little.cab.delivery.record', 'Delivery Record'),
            ('little.cab.get.delivery.wizard', 'Delivery Wizard'),
        ],
        string='Parent Record',
        ondelete='cascade'
    )
    name = fields.Char('Item Name', readonly=True)
    quantity = fields.Integer('Quantity', readonly=True)
    size = fields.Char('Size', readonly=True)
    price = fields.Float('Price', readonly=True)
    weight = fields.Float('Weight (kg)', readonly=True)
    dimensions = fields.Char('Dimensions (LxHxD cm)', readonly=True)


class LittleCabDeliveryRecord(models.Model):
    _name = 'little.cab.delivery.record'
    _description = 'Little Cab Delivery Record'
    _inherit = ['little.cab.delivery.details.base']

    picking_id = fields.Many2one('stock.picking', string='Picking', readonly=True, copy=False)
    status_filter = fields.Char('Status Filter', help="Optional: Filter deliveries by status (e.g., 'completed', 'active')")
    manifest_item_ids = fields.One2many(
        'little.cab.manifest.item',
        'parent_id',
        string='Manifest Items'
    )

    @api.depends('external_id', 'picking_id.sale_id')
    def _compute_sale_order_id(self):
        for record in self:
            if record.external_id:
                sale_order = self.env['sale.order'].search([('name', '=', record.external_id)], limit=1)
                record.sale_order_id = sale_order.id
            elif record.picking_id:
                record.sale_order_id = record.picking_id.sale_id.id
            else:
                record.sale_order_id = False

    def action_view_sales_order(self):
        self.ensure_one()
        if self.sale_order_id:
            return {
                'type': 'ir.actions.act_window',
                'res_model': 'sale.order',
                'view_mode': 'form',
                'res_id': self.sale_order_id.id,
                'target': 'current',
            }
        else:
            raise UserError("No sales order found for this delivery record.")

    @api.model
    def action_refresh_little_deliveries(self):
        """Bulk-refresh all active (non-terminal) Little Cab delivery records.
        Called by the 'Sync Deliveries' button in the list view header.
        """
        terminal_states = ['delivered', 'canceled_little', 'canceled_merchant', 'returned']
        active_records = self.search([
            ('little_delivery_id', '!=', False),
            ('little_delivery_workflow_state', 'not in', terminal_states),
        ])

        success_count = 0
        error_count = 0
        for record in active_records:
            try:
                record.fetch_delivery_details()
                success_count += 1
            except Exception as e:
                _logger.warning(
                    "Failed to refresh Little Cab record %s (trip %s): %s",
                    record.id, record.little_delivery_id, e
                )
                error_count += 1

        _logger.info(
            "Sync All Little Cab Deliveries: %d refreshed, %d errors.",
            success_count, error_count
        )
        return True

    def fetch_delivery_details(self):
        for record in self:
            if not record.picking_id or not record.picking_id.carrier_id:
                raise UserError(_("Cannot fetch details. Carrier "
                                "information is missing."))

            carrier = record.picking_id.carrier_id
            api = carrier._get_little_cab_api()

            _logger.info(
                "Fetching delivery details for Little Cab trip ID: %s",
                record.little_delivery_id
            )
            
            try:
                response = api.get_trip_status(record.little_delivery_id)
            except UserError as e:
                # Check if this is a "Trip Not found" error
                error_msg = str(e)
                if ('Trip Not found' in error_msg or
                        'Trip not found' in error_msg):
                    _logger.warning(
                        "Trip %s not found in Little Cab system. "
                        "Clearing tracking reference.",
                        record.little_delivery_id
                    )
                    # Use the carrier's method to handle this properly
                    carrier.little_cab_get_shipment_status(record.picking_id)
                    return True
                else:
                    # Re-raise other errors
                    raise

            if response and 'tripId' in response:
                _logger.info(
                    "Received response from Little Cab API: %s",
                    response
                )
                record._populate_from_little_details(response)
            else:
                message = (response.get('message', 'Unknown error')
                           if response else 'Connection Error')
                _logger.error(
                    "Failed to fetch Little Cab delivery details for "
                    "trip %s: %s",
                    record.little_delivery_id, message
                )
                raise UserError(
                    _("Failed to fetch Little Cab delivery details: %s")
                    % message)
        return True


class LittleCabListDeliveriesWizard(models.TransientModel):
    _name = 'little.cab.list.deliveries.wizard'
    _description = 'Fetch Multiple Little Cab Deliveries'

    status_filter = fields.Char('Status Filter', help="Optional: Filter deliveries by status (e.g., 'completed', 'active')")

    def fetch_deliveries(self):
        return {
            'name': _('Little Cab Deliveries'),
            'type': 'ir.actions.act_window',
            'res_model': 'little.cab.delivery.record',
            'view_mode': 'list,form',
            'target': 'current',
        }


class LittleCabGetDeliveryWizard(models.TransientModel):
    _name = 'little.cab.get.delivery.wizard'
    _description = 'Get Specific Little Cab Delivery Details'
    _inherit = 'little.cab.delivery.details.base'

    little_delivery_id_input = fields.Char('Little Cab Delivery ID', required=True)
    manifest_item_ids = fields.One2many(
        'little.cab.manifest.item',
        'parent_id',
        string='Manifest Items',
        readonly=True
    )

    def fetch_delivery_details(self):
        self.ensure_one()
        if not self.little_delivery_id_input:
            raise UserError(_("Please enter a Little Cab Delivery ID."))

        # Find any Little Cab carrier to make the API call
        little_carrier = self.env['delivery.carrier'].search([
            ('delivery_type', '=', 'little_cab')
        ], limit=1)
        if not little_carrier:
            raise UserError(
                _("No delivery carrier configured for Little Cab."))

        api = LittleApi(little_carrier)
        
        try:
            response = api.get_trip_status(self.little_delivery_id_input)
        except UserError as e:
            # Check if this is a "Trip Not found" error
            error_msg = str(e)
            if ('Trip Not found' in error_msg or
                    'Trip not found' in error_msg):
                raise UserError(
                    _("Trip ID '%s' was not found in the Little Cab "
                      "system.\n\n"
                      "This usually means:\n"
                      "• The trip was cancelled by the rider\n"
                      "• The trip ID is incorrect\n"
                      "• The trip has expired\n\n"
                      "If this trip was previously active in Odoo, "
                      "click 'Get Status' on the delivery order to clear "
                      "the tracking reference.") %
                    self.little_delivery_id_input
                )
            else:
                # Re-raise other errors
                raise

        # A successful response has 'tripId'; error response has 'message'.
        if not response or 'tripId' not in response:
            # Leverage the error parsing logic from the carrier model
            error_message = little_carrier._parse_little_error(
                response, _("Failed to fetch Little Cab delivery details."))
            raise UserError(error_message)

        # The details are the entire response object on success.
        self._populate_from_little_details(response)

        return {
            'name': _('Little Cab Delivery Details'),
            'type': 'ir.actions.act_window',
            'res_model': 'little.cab.get.delivery.wizard',
            'res_id': self.id,
            'view_mode': 'form',
            'target': 'new',
        }
