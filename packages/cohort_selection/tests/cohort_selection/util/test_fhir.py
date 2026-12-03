import pytest
from fhir.resources.R4B.coding import Coding
from fhir.resources.R4B.parameters import Parameters, ParametersParameter

from dataportal_generator.cohort_selection.util.fhir import extract_designation


@pytest.mark.parametrize(
    argnames=["parameters", "language", "fuzzy", "expected"],
    argvalues=[
        pytest.param(
            Parameters(
                parameter=[ParametersParameter(name="abc", valueString="xyz")],
            ),
            None,
            False,
            None,
            id="no-designation-params",
        ),
        pytest.param(
            Parameters(
                parameter=[
                    ParametersParameter(
                        name="designation",
                        part=[
                            ParametersParameter(name="language", valueCode="de"),
                            ParametersParameter(
                                name="use", valueCoding=Coding(code="display")
                            ),
                            ParametersParameter(name="value", valueString="äbc"),
                        ],
                    )
                ],
            ),
            "de",
            False,
            "äbc",
            id="matching-language-matching-use-1",
        ),
        pytest.param(
            Parameters(
                parameter=[
                    ParametersParameter(
                        name="designation",
                        part=[
                            ParametersParameter(name="language", valueCode="en"),
                            ParametersParameter(
                                name="use",
                                valueCoding=Coding(code="preferredForLanguage"),
                            ),
                            ParametersParameter(name="value", valueString="abc"),
                        ],
                    )
                ]
            ),
            "en",
            False,
            "abc",
            id="matching-language-matching-use-2",
        ),
        pytest.param(
            Parameters(
                parameter=[
                    ParametersParameter(
                        name="designation",
                        part=[
                            ParametersParameter(name="language", valueCode="de"),
                            ParametersParameter(
                                name="use", valueCoding=Coding(code="other")
                            ),
                            ParametersParameter(name="value", valueString="äbc"),
                        ],
                    )
                ],
            ),
            "de",
            False,
            None,
            id="matching-language-no-matching-use",
        ),
        pytest.param(
            Parameters(
                parameter=[
                    ParametersParameter(
                        name="designation",
                        part=[
                            ParametersParameter(name="language", valueCode="de-DE"),
                            ParametersParameter(
                                name="use", valueCoding=Coding(code="display")
                            ),
                            ParametersParameter(name="value", valueString="äbc"),
                        ],
                    )
                ],
            ),
            "de",
            False,
            None,
            id="exact-matching-does-not-match-extended-lang-code",
        ),
        pytest.param(
            Parameters(
                parameter=[
                    ParametersParameter(
                        name="designation",
                        part=[
                            ParametersParameter(name="language", valueCode="de-DE"),
                            ParametersParameter(
                                name="use", valueCoding=Coding(code="display")
                            ),
                            ParametersParameter(name="value", valueString="äbc"),
                        ],
                    )
                ],
            ),
            "de",
            True,
            "äbc",
            id="fuzzy-matching-matches-extended-lang-code",
        ),
    ],
)
def test_extract_designation(
    parameters: Parameters, language: str, fuzzy: bool, expected
):
    assert extract_designation(parameters, language, fuzzy) == expected
