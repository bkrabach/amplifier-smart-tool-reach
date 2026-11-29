class AmplifierReachError(RuntimeError):
    """A structured failure with a correction the caller can act on."""

    def __init__(self, code, message, *, details=None):
        super().__init__(message)
        self.code = code
        self.details = details or {}

    def as_dict(self):
        return {"code": self.code, "message": str(self), "details": self.details}


def incomplete_result(value):
    """Describe an incomplete operation receipt without discarding partial work.

    Inspect the receipt, not arbitrary page content or individual result values.
    Adapters use the same rule for CLI exit codes and MCP's isError flag.
    """
    if not isinstance(value, dict):
        return None
    receipt = value.get("result", value) if "request_id" in value else value
    if not isinstance(receipt, dict):
        return None
    status = receipt.get("status")
    if receipt.get("effect") in {"unknown", "uncertain", "partial"}:
        status = "uncertain" if receipt["effect"] != "partial" else "partial"
    if status not in {"not_started", "partial", "failed", "unknown", "uncertain", "incomplete",
                      "cancelled", "interrupted", "inconclusive", "blocked"}:
        return None
    error = receipt.get("error")
    if isinstance(error, dict):
        return error
    return {
        "code": status,
        "message": receipt.get("message") or (
            "The requested work did not complete. Inspect the retained receipt and current target "
            "before choosing a fresh attempt; do not replay uncertain effects."
        ),
    }
