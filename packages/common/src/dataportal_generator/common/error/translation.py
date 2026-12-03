class MissingTranslationException(Exception):
    pass


class UnresolvableCodeSystemVersionError(ValueError):
    """
    Raised if the (latest) version of a code system cannot be determined from the terminology data source
    """
    pass
