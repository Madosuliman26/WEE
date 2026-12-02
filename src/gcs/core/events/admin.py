class AdminRequested:
    """Ask the bottomside admin server to do something (status, reboot, ...)."""

    def __init__(self, command, service=None):
        self.command = command
        self.service = service

    def __repr__(self):
        return f"AdminRequested(command={self.command}, service={self.service})"


class AdminResult:
    def __init__(self, command, ok, detail, data=None):
        self.command = command
        self.ok = ok
        self.detail = detail
        self.data = data or {}

    def __repr__(self):
        return f"AdminResult(command={self.command}, ok={self.ok}, detail={self.detail})"