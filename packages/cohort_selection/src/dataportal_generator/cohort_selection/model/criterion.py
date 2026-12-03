from abc import ABC
from typing import TYPE_CHECKING, Annotated, Generic, Literal, Union

if TYPE_CHECKING:
    from _typeshed import SupportsRead

from typing import Any

import yaml
from dataportal_generator.common.model.terminology import TermCode
from pydantic import BaseModel, Field, SerializeAsAny, model_validator
from typing_extensions import TypeVar, deprecated


class Expression(BaseModel):
    language: str = Field(default="text/fhirpath")
    expression: str

    @model_validator(mode="before")
    @classmethod
    def _validate_input(cls, data: Any) -> Any:
        match data:
            case str(v):
                return {"language": "text/fhirpath", "expression": v}
            case dict(v):
                return v
            case _:
                raise TypeError(f"Unsupported type '{type(data)}'")


class CriterionDefinitionSource(BaseModel):
    structure_definition: str = Field(alias="structureDefinition")
    scope: Expression | None = Field(default=None)


T = TypeVar("T")


class _CriterionIdentifier(BaseModel, ABC, Generic[T]):
    type: Literal["fixed", "binding"] = Field(default="binding")
    definition: T | None = Field(default=None)


class FixedCriterionIdentifier(_CriterionIdentifier[list[TermCode]]):
    type: Literal["fixed"]


class BindingCriterionIdentifier(_CriterionIdentifier[Expression]):
    type: Literal["binding"]


CriterionIdentifier = Annotated[Union[FixedCriterionIdentifier, BindingCriterionIdentifier], Field(discriminator="type")]


class CriterionValue(BaseModel):
    # TODO: Is 'type' still needed? Can't we extract it from the element definition
    type: Literal["code", "concept", "quantity", "age", "reference", "integer", "calculated", "reference"]
    definition: Expression
    optional: bool = Field(default=False)


class CriterionAttribute(BaseModel):
    name: str
    type: Literal["concept", "reference"] = Field(default="concept")
    definition: Expression
    optional: bool = Field(default=True)


class CriterionDefinition(BaseModel):
    """
    CriterionDefinition stores all necessary information to extract the queryable data from a FHIR resource.
    Care the combination of resource_type and context has to be unique.
    """

    name: str
    context: TermCode
    module: str
    definition_source: CriterionDefinitionSource = Field(alias="definitionSource")

    identifier: SerializeAsAny[CriterionIdentifier]
    time_restriction: Expression | None = Field(default=None, alias="timeRestriction")
    value: CriterionValue | None = Field(default=None)
    attributes: list[CriterionAttribute] = Field(default_factory=list)

    @deprecated("Use ``model_dump_json()``")
    def to_json(self, **kwargs) -> str:
        """
        Convert the object to a JSON string
        :return: JSON representation of the object, without None values
        """
        return self.model_dump_json(**kwargs)

    @classmethod
    @deprecated("Use ``model_validate``")
    def from_json(cls, json_data: dict[str, Any], **kwargs) -> "CriterionDefinition":
        """
        Convert the JSON data to a CriterionDefinition object
        :param json_data: JSON object to parse as an instance of this class
        :return: CriterionDefinition object
        """
        return cls.model_validate(json_data, **kwargs)

    @classmethod
    def model_validate_yaml(cls, data: "str | bytes | SupportsRead[str] | SupportsRead[bytes]") -> "CriterionDefinition":
        """
        Loads a model instance from YAML-formatted data
        :param data: YAML data/data source
        :return: ``CriterionDefinition`` instance
        """
        return cls.model_validate(yaml.safe_load(data))
