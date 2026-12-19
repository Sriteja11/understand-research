import importlib.util
import os
import socket
import sys
import shutil
import subprocess
from pathlib import Path


def bootstrap():
    root = Path(__file__).resolve().parent
    env_file = root / ".env"
    env_example = root / ".env.example"

    # 1. Initialize .env from .env.example if missing
    if not env_file.exists() and env_example.exists():
        print("Notice: .env not found. Initializing .env from .env.example...")
        shutil.copy(env_example, env_file)

    # 2. Re-exec with local .venv python if present and not currently active
    venv_py_win = root / ".venv" / "Scripts" / "python.exe"
    venv_py_unix = root / ".venv" / "bin" / "python"
    venv_py = venv_py_win if os.name == "nt" else venv_py_unix

    if venv_py.exists() and Path(sys.executable).resolve() != venv_py.resolve():
        args = [str(venv_py), str(Path(__file__).resolve())] + sys.argv[1:]
        sys.exit(subprocess.call(args))

    # 3. Check for core dependencies and auto-install if missing
    required = [
        "uvicorn",
        "fastapi",
        "chromadb",
        "sentence_transformers",
        "pymupdf",
        "pydantic_settings",
        "needle",
        "langfuse",
        "yaml",
        "numpy",
    ]
    missing = [pkg for pkg in required if importlib.util.find_spec(pkg) is None]

    if missing:
        print(f"Installing missing dependencies ({', '.join(missing)}) from requirements.txt...")
        uv_bin = shutil.which("uv")
        req_file = root / "requirements.txt"
        if uv_bin:
            cmd = [uv_bin, "pip", "install", "-r", str(req_file)]
        else:
            cmd = [sys.executable, "-m", "pip", "install", "-r", str(req_file)]
        subprocess.check_call(cmd)
        print("Dependencies installed successfully.\n")


def create_dual_stack_sockets(port: int) -> list[socket.socket]:
    """Bind IPv4 (0.0.0.0) and IPv6 (::) sockets so localhost resolves fast on Windows & Linux."""
    sockets: list[socket.socket] = []
    try:
        s4 = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        if os.name == "nt" and hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            s4.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        else:
            s4.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s4.bind(("0.0.0.0", port))
        s4.listen(2048)
        s4.setblocking(False)
        s4.set_inheritable(True)
        sockets.append(s4)

        bound_port = s4.getsockname()[1]
        s6: socket.socket | None = None
        try:
            s6 = socket.socket(socket.AF_INET6, socket.SOCK_STREAM)
            if hasattr(socket, "IPPROTO_IPV6") and hasattr(socket, "IPV6_V6ONLY"):
                s6.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
            if os.name == "nt" and hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
                s6.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            else:
                s6.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            s6.bind(("::", bound_port))
            s6.listen(2048)
            s6.setblocking(False)
            s6.set_inheritable(True)
            sockets.append(s6)
        except OSError:
            # IPv6 disabled or unavailable in container; IPv4 socket remains active
            if s6 is not None:
                try:
                    s6.close()
                except Exception:
                    pass
    except Exception:
        for sock in sockets:
            try:
                sock.close()
            except Exception:
                pass
        raise
    return sockets


if __name__ == "__main__":
    bootstrap()

    # Import app dependencies after bootstrap verification
    import uvicorn
    from backend.app.db.database import init_db
    from backend.app.observability import get_langfuse_client
    from backend.app.services.indexing_service import get_indexing_service
    from backend.app.services.retrieval_service import get_retrieval_service

    print("=" * 65)
    print("  EVIDENCE GROUNDED AI RESEARCH ASSISTANT")
    print("=" * 65)
    print("Initializing SQLite state, seed papers, and retrieval models...")
    init_db()
    idx_service = get_indexing_service()
    idx_service.index_seed_documents()
    retrieval = get_retrieval_service()
    retrieval.vector_store.get_all_chunks()
    get_langfuse_client()

    print("\nStarting application on http://localhost:8000")
    print("Open http://localhost:8000 in your browser to use the assistant.")
    print("API documentation available at http://localhost:8000/docs")
    print("=" * 65 + "\n")

    sockets = create_dual_stack_sockets(8000)
    try:
        config = uvicorn.Config(
            "backend.app.main:app",
            host="0.0.0.0",
            port=8000,
            reload=False,
            log_level="info"
        )
        server = uvicorn.Server(config)
        server.run(sockets=sockets)
    finally:
        for sock in sockets:
            try:
                sock.close()
            except Exception:
                pass
