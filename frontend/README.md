# VoxEdge Frontend

The Phase 2 frontend is a React and TypeScript single-page application built
with Vite. Its routes include login, registration, dashboard, voice assistant,
device control, activity, emergency events, and evaluation.

Run it from this directory after installing dependencies:

```bash
npm install
npm run dev
```

The development server is available at `http://localhost:5173`. Requests to
`/api` are proxied to the FastAPI backend at `http://127.0.0.1:8000`; start the
backend separately. See the [full project guide](../docs/PROJECT_GUIDE.md) for
the end-to-end request flow, environment setup, API routes, and limitations.

Useful scripts:

```bash
npm run lint
npm run build
npm run preview
```
