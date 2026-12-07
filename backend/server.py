"""Entry point: `uvicorn server:app --app-dir backend`.

The app is assembled in api/ (routers) on top of services/ (what the app does), the LLM layer
(llm/), the tools (ops/, toolbox.py) and the geometry kernel (kernel/). See README.md.
"""

from api import create_app

app = create_app()
