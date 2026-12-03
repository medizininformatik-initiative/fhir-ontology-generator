from dataportal_generator.common.error import NotFoundError


class MissingProfileError(NotFoundError):
    pass


class MissingElementError(NotFoundError):
    pass
