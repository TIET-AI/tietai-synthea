"""Illustrative profile only: these URIs make no national conformance claim."""

from synthea.export.profiles import ExportProfile

PROFILE = ExportProfile(
    code='test-core',
    name='Testonia Core (fixture)',
    profiles={kind: 'https://example.org/fhir/StructureDefinition/test-' + kind
              for kind in ('Patient', 'Condition', 'Encounter', 'Observation')},
    vital_signs_profile='https://example.org/fhir/StructureDefinition/test-vitals',
    bundle_type='collection',
)


def profile_factory():
    return PROFILE
