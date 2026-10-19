"""P0-15 extras: the event union is a discriminated oneOf, and the schema is cached on the app."""

from threadhaven_api.main import create_app
from threadhaven_api.openapi import custom_openapi


def test_run_event_is_a_oneof_discriminated_on_type() -> None:
    schema = create_app().openapi()["components"]["schemas"]["RunEvent"]

    assert len(schema["oneOf"]) == 9
    assert schema["discriminator"]["propertyName"] == "type"


def test_event_models_reference_components_not_defs() -> None:
    schema = create_app().openapi()

    assert "$defs" not in schema["components"]["schemas"]["RunEvent"]
    assert "#/$defs" not in str(schema["components"]["schemas"])


def test_the_schema_is_cached_on_the_app() -> None:
    app = create_app()

    first = custom_openapi(app)

    assert app.openapi_schema is first
    assert custom_openapi(app) is first
    assert app.openapi() is first
