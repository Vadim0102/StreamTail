import json
import time
from pathlib import Path
from app.utils.paths import get_app_data_dir
from app.utils.logger import logger
from app.utils.log_redact import redact as _redact_text

# Run id per process start
_RUN_ID = time.strftime("%Y%m%d_%H%M%S")

_logs_dir = get_app_data_dir() / "logs"
_raw_dir = _logs_dir / "raw"
try:
    _raw_dir.mkdir(parents=True, exist_ok=True)
except Exception as e:
    logger.debug(f"raw_log: cannot create raw logs dir: {e!r}")


def _sanitize_for_raw(payload):
    # Best-effort redaction similar to ChatService
    sensitive_subs = ("token", "secret", "key", "cookie", "auth", "session", "password", "perm_key", "stream_key", "access_token", "refresh_token", "email")

    def sanitize(obj):
        if isinstance(obj, dict):
            out = {}
            for k, v in obj.items():
                kl = str(k).lower()
                if any(sub in kl for sub in sensitive_subs):
                    out[k] = "<REDACTED>"
                else:
                    out[k] = sanitize(v)
            return out
        elif isinstance(obj, (list, tuple)):
            return [sanitize(x) for x in obj]
        elif isinstance(obj, str):
            # строки целиком (сырой JSON / IRC-строки) тоже могут содержать токены
            return _redact_text(obj)
        else:
            return obj

    return sanitize(payload)


def _obj_to_primitive(obj, _depth=0, _max_depth=3):
    """Try to convert arbitrary objects (pytchat Chatdata, websocket messages, etc.)
    into JSON-serializable primitives by inspecting attributes.
    """
    if _depth > _max_depth:
        return repr(obj)

    if obj is None:
        return None
    if isinstance(obj, (str, int, float, bool)):
        return obj
    if isinstance(obj, dict):
        return {k: _obj_to_primitive(v, _depth + 1, _max_depth) for k, v in obj.items()}
    if isinstance(obj, (list, tuple, set)):
        return [_obj_to_primitive(x, _depth + 1, _max_depth) for x in obj]

    # If object has a to_dict or to_json
    if hasattr(obj, "to_dict") and callable(getattr(obj, "to_dict")):
        try:
            return _obj_to_primitive(obj.to_dict(), _depth + 1, _max_depth)
        except Exception:
            pass
    if hasattr(obj, "to_json") and callable(getattr(obj, "to_json")):
        try:
            return _obj_to_primitive(obj.to_json(), _depth + 1, _max_depth)
        except Exception:
            pass

    # dataclass-like or objects with __dict__
    if hasattr(obj, "__dict__"):
        try:
            return {k: _obj_to_primitive(v, _depth + 1, _max_depth) for k, v in vars(obj).items() if not k.startswith("_")}
        except Exception:
            pass

    # Fallback: try iterating attributes
    try:
        out = {}
        for attr in dir(obj):
            if attr.startswith("_"):
                continue
            try:
                val = getattr(obj, attr)
                if callable(val):
                    continue
                out[attr] = _obj_to_primitive(val, _depth + 1, _max_depth)
            except Exception:
                continue
        if out:
            return out
    except Exception:
        pass

    # ultimate fallback
    try:
        return repr(obj)
    except Exception:
        return str(obj)


def write_raw(platform: str, payload, event: str | None = None, redact: bool = True) -> None:
    """Append a raw JSON line for the given platform.
    payload can be any JSON-serializable object; if not serializable, try to
    convert it to primitives via _obj_to_primitive, then sanitize if requested.
    """
    try:
        filename = _raw_dir / f"raw_{platform}_{_RUN_ID}.ndjson"

        prim = None
        if isinstance(payload, (dict, list)):
            prim = payload
        else:
            try:
                prim = _obj_to_primitive(payload)
            except Exception:
                prim = repr(payload)

        if redact:
            try:
                prim = _sanitize_for_raw(prim)
            except Exception:
                pass

        try:
            line = {
                "ts": int(time.time() * 1000),
                "event": event or "raw",
                "payload": prim
            }
            with open(filename, "a", encoding="utf-8") as f:
                f.write(json.dumps(line, ensure_ascii=False) + "\n")
        except TypeError:
            # fallback to repr
            with open(filename, "a", encoding="utf-8") as f:
                line = {
                    "ts": int(time.time() * 1000),
                    "event": event or "raw",
                    "payload_repr": _redact_text(repr(payload)) if redact else repr(payload)
                }
                f.write(json.dumps(line, ensure_ascii=False) + "\n")
    except Exception as e:
        logger.debug(f"raw_log.write_raw failed for {platform}: {e!r}")
