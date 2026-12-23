"""A single pending camera frame per background tracker, with no idle polling."""
import threading


class FrameWorker:
    def __init__(self, name, target):
        self._thread = threading.Thread(name=name, target=target, daemon=True)
        self._ready = threading.Condition()
        self._frame = None
        self._closed = False
        self._started = False

    def submit(self, frame):
        with self._ready:
            if self._closed:
                return
            self._frame = frame
            if not self._started:
                self._thread.start()
                self._started = True
            self._ready.notify()

    def frames(self):
        while True:
            with self._ready:
                self._ready.wait_for(lambda: self._frame is not None or self._closed)
                if self._closed:
                    return
                frame, self._frame = self._frame, None
            yield frame

    def running(self):
        return self._thread.is_alive()

    def close(self):
        with self._ready:
            self._closed = True
            self._frame = None
            self._ready.notify_all()
        if self._started:
            self._thread.join(timeout=3)
