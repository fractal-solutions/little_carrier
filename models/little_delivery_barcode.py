from odoo import fields, models


class LittleDeliveryBarcode(models.Model):
    _name = 'little.delivery.barcode'
    _description = 'Little Cab Delivery Barcode Requirement'

    picking_id = fields.Many2one('stock.picking', string='Delivery Order', required=True, ondelete='cascade')
    value = fields.Char(string='Barcode Value', required=True,
                        help='The specific value of the barcode to be scanned.')
    type = fields.Selection([
        ('CODE39', 'CODE39'),
        ('QR', 'QR Code'),
    ], string='Barcode Type', default='CODE39', required=True)
