# Code System Concept Designation Resolution

The aim of this feature is to provide an interface for retrieving concept display values (designations) for a set of
supported languages that will be displayed to the user in the portal. The feature is split into two parts:

## Desgination Resolver

A FHIR server will be the source for the concept designations. Relevant resources are the `CodeSystem` FHIR resources
themselves as well as code system supplements that provide additional designations for concepts in the code system.

### Capabilities

The resolver should be able to:
* Aquire knowledge about the available code system supplements that can be used to resolve designations for a given 
  code system.
* Do bulk lookups of concept designations and ensure that relevant supplements are used.
* Store/cache results to avoid repeated lookups and in way that enables caching in CI pipeline runs.
* Handle changes in the translation context, i.e. detect if the available supplements have changed between runs and 
  re-resolve designations if necessary.
* Provide a simple interface for other components to retrieve designations. Passing just the code system URL, code, and
  (optional) version should suffice to retrieve the designations for a concept. The lookup should be fast since it is
  done for millions of concepts.