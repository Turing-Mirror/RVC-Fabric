"""Bounded, independent output workers. Slow sinks drop old blocks."""
import queue
import sys
import threading
import traceback

import numpy as np


class OutputDestination:
    def __init__(self, name, write, capacity=3):
        self.name = name
        self.write = write
        self.queue = queue.Queue(maxsize=capacity)
        self.stopped = threading.Event()
        self.dropped = 0
        self.error = None
        self.thread = threading.Thread(target=self._run, name="output-" + name, daemon=True)
        self.thread.start()

    def publish(self, block):
        if self.stopped.is_set():
            return
        try:
            self.queue.put_nowait(block)
        except queue.Full:
            self.dropped += 1
            try:
                self.queue.get_nowait()
            except queue.Empty:
                pass
            try:
                self.queue.put_nowait(block)
            except queue.Full:
                self.dropped += 1

    def _run(self):
        while not self.stopped.is_set():
            try:
                block = self.queue.get(timeout=0.1)
            except queue.Empty:
                continue
            try:
                self.write(block)
            except Exception as error:
                self.error = error
                self.stopped.set()
                # This destination stops for good; leave the reason in the worker log.
                # stderr, because the DSP worker does not keep stdout.
                print("output destination %s stopped" % self.name, file=sys.stderr, flush=True)
                traceback.print_exc(file=sys.stderr)
                sys.stderr.flush()

    def close(self):
        self.stopped.set()
        self.thread.join(timeout=0.25)


class OutputDistributor:
    def __init__(self, destinations, capacity=3):
        self.destinations = [
            OutputDestination(name, write, capacity) for name, write in destinations.items()
        ]

    def publish(self, samples):
        # One immutable snapshot shared by independent consumers. Conversion is
        # performed by each sink on its own worker, never by the inference thread.
        block = np.array(samples, dtype=np.float32, copy=True)
        block.setflags(write=False)
        for destination in self.destinations:
            destination.publish(block)

    def close(self):
        for destination in self.destinations:
            destination.close()
