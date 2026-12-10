"""One-command launcher for Kirana Store Agent Web UI & MCP Backend."""

import uvicorn

if __name__ == "__main__":
    uvicorn.run("server:app", host="127.0.0.1", port=8000, reload=False)
