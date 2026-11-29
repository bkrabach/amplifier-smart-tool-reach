class AmplifierReachError(RuntimeError):
    """A structured failure with a correction the caller can act on."""

    def __init__(self, code, message, *, details=None):
        super().__init__(message)
        self.code = code
        self.details = details or {}

    def as_dict(self):
        return {"code": self.code, "message": str(self), "details": self.details}
