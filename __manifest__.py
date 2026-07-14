{
    'name': "Little Cab Delivery",
    'summary': """
        Integrate Odoo with Little Cab for last-mile delivery.
    """,
    'description': """
        Integrates Little Cab services with Odoo's delivery system.
    """,
    'author': 'Nathan',
    'license': 'LGPL-3',
    'website': 'https://www.janibeauty.com',
    'category': 'Delivery',
    'version': '19.0.1.0.0',
    'license': 'LGPL-3',
    'depends': [
        'delivery',
        'stock_delivery',
        'sale_stock',
        'stock',
    ],
    'data': [
        'security/ir.model.access.csv',
        'views/delivery_carrier_views.xml',
        'views/little_details_views.xml',
        'views/stock_picking_views.xml',

    ],
    'assets': {
        'web.assets_backend': [
            'little_carrier/static/src/js/**/*',
            'little_carrier/static/src/xml/**/*',
        ]
    },
    'installable': True,
    'application': False,
}
