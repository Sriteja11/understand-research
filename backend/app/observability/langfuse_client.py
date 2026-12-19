import os
import logging
import threading
from contextlib import contextmanager
from typing import Optional, Dict, Any, List, Generator
from backend.app.config import settings, is_placeholder_secret

logger = logging.getLogger(__name__)

_langfuse_client = None
_client_initialized = False
_client_lock = threading.Lock()


class NoOpObservation:
    """Fallback no-op observation when Langfuse is not enabled or unavailable."""
    def __init__(self):
        self.id = None
        self.trace_id = None

    def update(self, **kwargs):
        pass

    def end(self):
        pass


def get_langfuse_client():
    """Retrieve or initialize the singleton Langfuse client."""
    global _langfuse_client, _client_initialized

    if _client_initialized:
        return _langfuse_client

    with _client_lock:
        if _client_initialized:
            return _langfuse_client

        if not settings.langfuse_enabled:
            logger.info("Langfuse observability is disabled by configuration.")
            _langfuse_client = None
            _client_initialized = True
            return None

        public_key = settings.langfuse_public_key or os.environ.get("LANGFUSE_PUBLIC_KEY")
        secret_key = settings.langfuse_secret_key or os.environ.get("LANGFUSE_SECRET_KEY")
        host = settings.langfuse_base_url or os.environ.get("LANGFUSE_BASE_URL") or os.environ.get("LANGFUSE_HOST")

        if is_placeholder_secret(public_key) or is_placeholder_secret(secret_key):
            logger.warning("Langfuse credentials not found. Tracing will run in no-op mode.")
            _langfuse_client = None
            _client_initialized = True
            return None

        try:
            from langfuse import Langfuse
            client = Langfuse(
                public_key=public_key,
                secret_key=secret_key,
                host=host
            )
            if client.auth_check():
                logger.info("Langfuse client authenticated successfully.")
            else:
                logger.warning("Langfuse auth_check failed. Traces may not be accepted.")
            _langfuse_client = client
        except Exception as e:
            logger.error(f"Failed to initialize Langfuse client: {e}")
            _langfuse_client = None
        finally:
            _client_initialized = True

        return _langfuse_client


def is_tracing_enabled() -> bool:
    """Return True if Langfuse client is active and configured."""
    return get_langfuse_client() is not None


def _safe_wrap_cm(cm: Any, fallback_value: Any, log_label: str) -> Generator[Any, None, None]:
    """Enter and exit a Langfuse context manager safely without masking caller exceptions."""
    try:
        entered = cm.__enter__()
    except Exception as e:
        logger.debug(f"Langfuse {log_label} __enter__ error: {e}")
        yield fallback_value
        return

    exc_info = (None, None, None)
    try:
        yield entered
    except BaseException as exc:
        exc_info = (type(exc), exc, exc.__traceback__)
        raise
    finally:
        try:
            cm.__exit__(*exc_info)
        except Exception as e:
            logger.debug(f"Langfuse {log_label} __exit__ error: {e}")


@contextmanager
def trace_context(
    name: str,
    as_type: str = "span",
    input: Optional[Any] = None,
    output: Optional[Any] = None,
    metadata: Optional[Dict[str, Any]] = None,
    model: Optional[str] = None,
    model_parameters: Optional[Dict[str, Any]] = None,
    usage_details: Optional[Dict[str, int]] = None,
    level: Optional[str] = None,
    status_message: Optional[str] = None,
    **kwargs
) -> Generator[Any, None, None]:
    """Context manager for creating a Langfuse observation (span, generation, retriever, etc.)."""
    client = get_langfuse_client()
    if not client:
        yield NoOpObservation()
        return

    try:
        cm = client.start_as_current_observation(
            name=name,
            as_type=as_type,
            input=input,
            output=output,
            metadata=metadata,
            model=model,
            model_parameters=model_parameters,
            usage_details=usage_details,
            level=level,
            status_message=status_message,
            **kwargs
        )
    except Exception as e:
        logger.debug(f"Langfuse trace_context error for '{name}': {e}")
        yield NoOpObservation()
        return

    yield from _safe_wrap_cm(cm, NoOpObservation(), f"trace_context '{name}'")


@contextmanager
def propagate_trace_attributes(
    session_id: Optional[str] = None,
    user_id: Optional[str] = None,
    tags: Optional[List[str]] = None,
    metadata: Optional[Dict[str, Any]] = None,
    version: Optional[str] = None,
    trace_name: Optional[str] = None
) -> Generator[None, None, None]:
    """Context manager to propagate trace-level attributes (session_id, tags, user_id, etc.)."""
    client = get_langfuse_client()
    if not client:
        yield
        return

    try:
        from langfuse import propagate_attributes
        clean_metadata = None
        if metadata:
            # Ensure metadata keys are alphanumeric strings for Langfuse attribute propagation
            clean_metadata = {
                str(k).replace("-", "_").replace(" ", "_"): str(v)[:200] if not isinstance(v, (int, float, bool)) else v
                for k, v in metadata.items()
            }

        cm = propagate_attributes(
            session_id=session_id,
            user_id=user_id,
            tags=tags,
            metadata=clean_metadata,
            version=version,
            trace_name=trace_name
        )
    except Exception as e:
        logger.debug(f"Langfuse propagate_trace_attributes error: {e}")
        yield
        return

    yield from _safe_wrap_cm(cm, None, "propagate_trace_attributes")


def get_trace_id() -> Optional[str]:
    """Retrieve active trace ID from OpenTelemetry context."""
    client = get_langfuse_client()
    if not client:
        return None
    try:
        return client.get_current_trace_id()
    except Exception:
        return None


def record_score(
    trace_id: str,
    name: str,
    value: float,
    comment: Optional[str] = None,
    data_type: Optional[str] = "NUMERIC"
) -> bool:
    """Record an evaluation or feedback score against a trace in Langfuse."""
    client = get_langfuse_client()
    if not client or not trace_id:
        return False
    try:
        client.create_score(
            trace_id=trace_id,
            name=name,
            value=value,
            comment=comment,
            data_type=data_type
        )
        return True
    except Exception as e:
        logger.error(f"Failed to record score in Langfuse: {e}")
        return False


def flush_traces():
    """Flush pending traces to Langfuse."""
    client = get_langfuse_client()
    if client:
        try:
            client.flush()
        except Exception as e:
            logger.debug(f"Langfuse flush error: {e}")


def shutdown_tracing():
    """Gracefully shutdown Langfuse client and flush remaining observations."""
    client = get_langfuse_client()
    if client:
        try:
            client.shutdown()
        except Exception as e:
            logger.debug(f"Langfuse shutdown error: {e}")

