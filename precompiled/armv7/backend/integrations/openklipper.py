"""Frozen compatibility boundary for the K2 OpenKlipper integration."""


class OpenKlipper:
    name = 'openklipper'
    native = False

    def gcode(self, mr, command, settings):
        return mr.run_gcode(command)

    def subscription(self, objects):
        return objects

    def status(self, delta, previous):
        return delta

    def observe(self, status):
        pass

    def availability(self, controls):
        return controls
