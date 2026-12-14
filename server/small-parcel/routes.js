const { ShipmentInputError } = require('./index');
const { createOrderPreparation } = require('./order-preparation');

function shipmentHandler(handle) {
  return async (req, res, next) => {
    try {
      return res.json(await handle(req.body));
    } catch (error) {
      if (error instanceof ShipmentInputError) {
        return res.status(400).json({ error: 'invalid_shipment', message: error.message });
      }
      return next(error);
    }
  };
}

function mountSmallParcelRoutes(app, { catalog, service }) {
  app.get('/api/small-parcel/catalog', (_req, res, next) => {
    try {
      return res.json({ items: catalog.list() });
    } catch (error) {
      return next(error);
    }
  });

  app.post('/api/small-parcel/compare', shipmentHandler((input) => service.compare(input)));
  app.post('/api/small-parcel/prepare-order', shipmentHandler(createOrderPreparation({ service })));
}

module.exports = { mountSmallParcelRoutes };
