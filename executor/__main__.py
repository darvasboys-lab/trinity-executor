"""Start the independent local-only service."""
import uvicorn

if __name__ == "__main__":
    uvicorn.run("executor.app:app", host="127.0.0.1", port=8775)
