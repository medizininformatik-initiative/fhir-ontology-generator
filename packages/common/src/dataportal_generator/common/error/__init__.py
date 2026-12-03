class NotFoundError(Exception):
    pass


class UnsupportedError(Exception):
    pass


class MissingRequirementError(Exception):
    """
    Raise if a requirement of a process/step is missing
    """
