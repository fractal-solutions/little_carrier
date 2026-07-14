from odoo import fields, models, api, _
from odoo.exceptions import UserError, ValidationError
import logging
from markupsafe import Markup

_logger = logging.getLogger(__name__)


class StockPicking(models.Model):
    _inherit = 'stock.picking'

    little_delivery_workflow_state = fields.Selection([
        ('draft', 'Draft (Little Cab)'),
        ('pending_courier', 'Pending Courier Assignment'),
        ('courier_pickup_en_route', 'Courier En Route to Pickup'),
        ('courier_pickup_imminent', 'Courier Arriving at Pickup'),
        ('pickup_complete', 'Pickup Completed'),
        ('courier_dropoff_en_route', 'Courier En Route to Dropoff'),
        ('courier_dropoff_imminent', 'Courier Arriving at Dropoff'),
        ('delivered', 'Delivered'),
        ('canceled_little', 'Canceled by Little Cab'),
        ('canceled_merchant', 'Canceled by Merchant'),
        ('returned', 'Returned by Little Cab'),
        ('done_picking', 'Odoo Picking Done'),
    ], string='Little Cab Delivery Workflow Status', default='draft', copy=False)

    delivery_id = fields.Char(
        string='Little Cab Delivery Reference',
        copy=False,
        help="The unique ID provided by Little Cab for this delivery."
    )
    
    tracking_url = fields.Char(
        string='Little Tracking URL',
        copy=False,
        help="URL to track the Little Cab delivery."
    )

    currency_id = fields.Many2one(
        'res.currency',
        string='Currency',
        default=lambda self: self.env.company.currency_id,
        required=False,
        help="The currency used to record the delivery fee."
    )
    
    # Note: tracking_url is already on stock.picking, but we might want to ensure it's used correctly
    # courier_tracking_ref can also be used for the delivery ID.
    
    # We will reuse the existing currency_id field on stock.picking if available,
    # or add it if necessary for delivery_fee.
    
    external_delivery_id = fields.Char(string='External Delivery ID', copy=False, index=True,
                                       help="ID from the external delivery system")
    courier_name = fields.Char(string='Courier Name')
    courier_phone = fields.Char(string='Courier Phone')
    courier_vehicle_type = fields.Char(string='Courier Vehicle Type')
    courier_vehicle_color = fields.Char(string='Courier Vehicle Color')
    courier_vehicle_make = fields.Char(string='Courier Vehicle Make')
    courier_vehicle_model = fields.Char(string='Courier Vehicle Model')
    courier_license_plate = fields.Char(string='Courier Vehicle Plate')
    courier_lat = fields.Float(string='Courier Latitude', digits=(16, 7))
    courier_lng = fields.Float(string='Courier Longitude', digits=(16, 7))
    courier_imminent = fields.Boolean(string='Courier Imminent', 
                                      copy=False,help="Flag that is set to true when the courier is 1 minute away from the pickup or dropoff location.")
    delivery_fee = fields.Monetary(string='Delivery Fee', currency_field='currency_id')
    delivery_status = fields.Char(string='Delivery Status')

    x_little_deliverable_action = fields.Selection([
        ('deliverable_action_meet_at_door', 'Meet at Door'),
        ('deliverable_action_leave_at_door', 'Leave at Door'),
    ], string='Little Cab Deliverable Action', default='deliverable_action_meet_at_door',
       help="Specify the primary action for the courier to take on a delivery for Little Cab.")

    x_pickup_notes = fields.Char(string='Pickup Notes', help="Specific instructions for the courier at the pickup location.")

    # Dropoff Verification Fields
    x_little_dropoff_signature_enabled = fields.Boolean(
        string='Require Signature',
        help='If true, a signature must be collected at dropoff.'
    )

    x_little_dropoff_barcodes_ids = fields.One2many(
        'little.delivery.barcode', 'picking_id', string='Dropoff Barcodes',
        help='Specific barcodes that must be scanned at dropoff.'
    )

    x_little_dropoff_pincode_enabled = fields.Boolean(
        string='Require PIN Code',
        help='If true, a PIN code must be verified at dropoff.'
    )
    
    x_little_dropoff_identification_min_age = fields.Integer(
        string='Min Age for ID Check',
        help='Minimum age requirement for identification verification at dropoff.'
    )

    x_little_dropoff_picture_required = fields.Boolean(
        string='Require Picture Proof',
        help='If true, the courier must capture an image as proof of delivery.'
    )

    x_little_dropoff_notes = fields.Char(
        string='Dropoff Notes (Little Cab)',
        help="Additional instructions for the courier at the dropoff location.",
        size=280
    )

    little_request_in_progress = fields.Boolean(
        string='Little Cab Request In Progress',
        copy=False,
        help="Technical flag used to prevent multiple concurrent Little Cab requests "
             "for the same delivery."
    )

    def send_to_shipper(self):
        """
        Calls the carrier's send_shipping method for the picking.
        This is the method called by the 'Call Little Cab' button.
        """
        self.ensure_one()
        if self.carrier_id:
            # This is a generic method that will dispatch to the correct carrier
            self.carrier_id.send_shipping(self)
        return {
            'type': 'ir.actions.act_window_close'
        }

    def call_little_cab_shipper(self):
        """
        Wrapper method to call the standard send_to_shipper action.
        This provides a unique name for the button in the view to avoid
        conflicts with other carrier modules.
        """
        self.ensure_one()

        # Block double‑clicks / concurrent calls at the business level
        if self.little_request_in_progress:
            raise UserError(_(
                "A Little Cab request is already in progress for this delivery. "
                "Please wait for it to complete or refresh the page."
            ))

        try:
            if self.carrier_id and self.carrier_id.delivery_type == 'little_cab':
                _logger.info(
                    "Starting Little Cab request and clearing previous delivery info "
                    "for picking %s", self.name
                )
                # Mark as in progress so the button can be visually disabled
                self.little_request_in_progress = True

                # Clear previous Little Cab tracking info before making a new request
                self.write({
                    'delivery_id': False,
                    'tracking_url': False,
                    'carrier_tracking_ref': False,
                    'little_delivery_workflow_state': 'draft',
                    'courier_name': False,
                    'courier_phone': False,
                    'courier_vehicle_type': False,
                    'courier_vehicle_color': False,
                    'courier_vehicle_make': False,
                    'courier_vehicle_model': False,
                    'courier_license_plate': False,
                    'courier_lat': 0.0,
                    'courier_lng': 0.0,
                    'courier_imminent': False,
                    'delivery_fee': 0.0,
                    'delivery_status': False,
                    'external_delivery_id': False,
                })

            return self.send_to_shipper()
        finally:
            # Always reset the flag so we don't get stuck in "in progress"
            # if there is an error or once the call completes.
            if self.little_request_in_progress:
                self.little_request_in_progress = False
    
    def cancel_shipment(self):
        """
        Calls the carrier's cancel_shipment method for the picking.
        This is the method called by the 'Cancel Delivery' button.
        """
        self.ensure_one()
        
        if self.carrier_id:
            self.carrier_id.cancel_shipment(self)
        return {
            'type': 'ir.actions.act_window_close'
        }

    def get_little_shipment_status(self):
        """
        Manually fetches the latest delivery status from the Little Cab API.
        This method is called by the "Get Status (Little Cab)" button.
        Opens a wizard showing all delivery metadata after fetching.
        """
        self.ensure_one()
        if not self.carrier_id or self.carrier_id.delivery_type != 'little_cab':
            return True
        
        if not self.carrier_tracking_ref:
            raise UserError(_(
                "This delivery does not have a Little Cab tracking reference."
            ))
        
        # Fetch status and get the API response
        trip_id = self.carrier_tracking_ref
        little_api = self.carrier_id._get_little_cab_api()
        
        try:
            response = little_api.get_trip_status(trip_id)
        except UserError as e:
            # Check if this is a "Trip Not found" error
            error_msg = str(e)
            if 'Trip Not found' in error_msg or 'Trip not found' in error_msg:
                # Use the carrier's method to handle this properly
                self.carrier_id.little_cab_get_shipment_status(self)
                return {
                    'type': 'ir.actions.client',
                    'tag': 'reload',
                }
            else:
                # Re-raise other errors
                raise
        
        # Update the picking with the status
        if response and 'tripId' in response:
            self.carrier_id.little_cab_get_shipment_status(self)
        
        # Create wizard and populate with the response data
        wizard = self.env['little.cab.get.delivery.wizard'].create({
            'little_delivery_id_input': trip_id,
        })
        
        # Populate wizard with the API response (avoid duplicate API call)
        if response and 'tripId' in response:
            wizard._populate_from_little_details(response)
        
        # Open the wizard showing all metadata
        return {
            'name': _('Little Cab Delivery Details'),
            'type': 'ir.actions.act_window',
            'res_model': 'little.cab.get.delivery.wizard',
            'res_id': wizard.id,
            'view_mode': 'form',
            'target': 'new',
        }
