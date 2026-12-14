# Customer Agent

A customer service workbench with a Node.js API, a browser interface, and a Python agent for email triage, reply drafting, troubleshooting and after-sales review. The code includes adapters for order lookup and knowledge retrieval.

## Layout

- `frontend/` and `server/` contain the workbench and API. `server.js` is the Node entry point.
- `agent/` contains the FastAPI application, the agent graph, prompt templates, and retrieval adapters.
- `migrations/` and `server/migrations/` contain database schema migrations.
- `table-manager/` contains the tabular workbench.

## Local configuration

Install the JavaScript dependencies with `npm ci` in this directory. The table manager has its own lockfile, so run `npm ci` in `table-manager/` as well for the PostgreSQL integrations. The Python agent declares its dependencies in `agent/pyproject.toml` and requires Python 3.12 or newer. Install the agent in a virtual environment, prepare local databases and knowledge sources, then configure the services using `config.example.json` and `agent/.env.example` as references. The example configuration uses loopback networking and placeholder values. Outbound mail, fulfillment, model providers, and other integrations require your own setup.

This is a source snapshot. Customer correspondence, order exports, knowledge data, evaluation fixtures, production configuration, and access credentials are maintained separately. Data-backed flows need locally supplied replacement data before they can run. Some installation profiles and evaluation commands in the original project require those private assets.
