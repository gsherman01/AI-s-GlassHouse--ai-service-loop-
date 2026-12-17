class LRUCache:
    """A fixed-size cache that evicts the least recently used key."""

    def __init__(self, capacity: int):
        if capacity <= 0:
            raise ValueError("capacity must be positive")
        self.capacity = capacity
        self._data = {}
        self._order = []  # oldest first

    def get(self, key, default=None):
        """Return the value for key, or default if missing."""
        if key not in self._data:
            return default
        return self._data[key]

    def put(self, key, value):
        """Insert or update key, evicting the oldest entry when full."""
        if key in self._data:
            self._data[key] = value
            return
        if len(self._data) > self.capacity:
            oldest = self._order.pop(0)
            del self._data[oldest]
        self._data[key] = value
        self._order.append(key)

    def __len__(self):
        return len(self._data)
