import threading
import time

# --- Thread-Safe In-Memory Cache with Per-Key TTL ---

CACHE_TTL_SECONDS = 300  # Default 5 minutes
_cache = {}
_lock = threading.Lock()


def set(key, value, ttl=None):
    """Stores a value in the cache with an expiration timestamp."""
    ttl_seconds = CACHE_TTL_SECONDS if ttl is None else ttl
    expires_at = time.time() + ttl_seconds
    with _lock:
        _cache[key] = {
            'value': value,
            'timestamp': time.time(),
            'expires_at': expires_at,
        }


def get(key):
    """
    Retrieves a value from the cache if it exists and has not expired.
    Returns None if the key is not found or the item has expired.
    """
    now = time.time()
    with _lock:
        item = _cache.get(key)
        if item is None:
            return None

        if now > item['expires_at']:
            del _cache[key]
            return None

        return item['value']


def delete(key):
    """Removes a single key from the cache if present."""
    with _lock:
        _cache.pop(key, None)


def flush():
    """Clears the entire cache."""
    with _lock:
        _cache.clear()
