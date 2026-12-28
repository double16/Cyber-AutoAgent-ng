from types import SimpleNamespace

from modules.utils.openinference import OpenInferenceExporter, enrich_span


def test_model_usage_and_copy():
    span = SimpleNamespace(attributes={"gen_ai.operation.name": "chat", "gen_ai.request.model": "model",
                                      "gen_ai.usage.input_tokens": 0, "gen_ai.usage.output_tokens": 5,
                                      "gen_ai.input.messages": "[]"})
    result = enrich_span(span)
    assert result._attributes["llm.token_count.total"] == 5
    assert result._attributes["openinference.span.kind"] == "LLM"
    assert result._attributes["llm.model_name"] == "model"
    assert "llm.model_name" not in span.attributes


def test_invalid_usage_and_container():
    for kind in ("chat", "invoke_agent", "execute_tool", "unknown"):
        result = enrich_span(SimpleNamespace(attributes={"gen_ai.operation.name": kind,
                                                       "gen_ai.usage.input_tokens": -1}))
        assert "llm.token_count.prompt" not in result._attributes


def test_exporter_lifecycle():
    exporter = OpenInferenceExporter(SimpleNamespace(export=lambda spans: len(spans),
                                                    shutdown=lambda: "closed",
                                                    force_flush=lambda timeout: timeout))
    assert exporter.export([SimpleNamespace(attributes={})]) == 1
    assert exporter.shutdown() == "closed"
    assert exporter.force_flush(10) == 10


def test_real_span_export_and_events():
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

    sink = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(OpenInferenceExporter(sink, phoenix=True)))
    with provider.get_tracer(__name__).start_as_current_span("model", attributes={
        "gen_ai.operation.name": "chat", "gen_ai.response.model": "actual",
        "gen_ai.usage.prompt_tokens": 7, "gen_ai.usage.completion_tokens": 3,
        "gen_ai.usage.cache_read_input_tokens": 2,
    }) as span:
        span.add_event("gen_ai.user.message", {"content": "hello"})
        span.add_event("gen_ai.choice", {"message": "world"})
    result = sink.get_finished_spans()[0]
    assert result.attributes["llm.token_count.total"] == 10
    assert "hello" in result.attributes["input.value"]
    assert "world" in result.attributes["output.value"]
    assert result.attributes["llm.model_name"] == "actual"
    provider.shutdown()


def test_backend_container_usage_and_modern_events():
    span = SimpleNamespace(attributes={"gen_ai.operation.name": "invoke_agent",
                                       "gen_ai.usage.total_tokens": 12}, events=[
        SimpleNamespace(name="gen_ai.client.inference.operation.details",
                        attributes={"gen_ai.output.messages": "[]"}),
        SimpleNamespace(name="unrelated", attributes={}),
        SimpleNamespace(name="gen_ai.choice", attributes={}),
    ])
    assert enrich_span(span)._attributes["gen_ai.usage.total_tokens"] == 12
    result = enrich_span(span, phoenix=True)._attributes
    assert "gen_ai.usage.total_tokens" not in result
    assert result["output.value"] == "[]"


def test_canonical_values_and_tool_fields():
    result = enrich_span(SimpleNamespace(attributes={
        "openinference.span.kind": "LLM", "llm.token_count.total": 99,
        "gen_ai.usage.input_tokens": True, "gen_ai.usage.prompt_tokens": 2,
        "gen_ai.usage.output_tokens": 3, "gen_ai.tool.name": "tool",
        "gen_ai.tool.call.arguments": "{}",
    }))._attributes
    assert result["llm.token_count.total"] == 99
    assert result["llm.token_count.prompt"] == 2
    assert result["tool.parameters"] == "{}"


def test_message_shapes_and_invalid_json():
    for value in ('invalid', '{}', '[null]', '[{"role":"user","parts":[{"text":"hi"}]}]'):
        result = enrich_span(SimpleNamespace(attributes={"gen_ai.input.messages": value}))._attributes
        assert result["input.value"] == value
    assert result["llm.input_messages.0.message.role"] == "user"
    assert "hi" in result["llm.input_messages.0.message.content"]


def test_strands_model_span_retains_workflow_metadata():
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
    from strands.telemetry.tracer import Tracer

    provider = TracerProvider()
    sink = InMemorySpanExporter()
    provider.add_span_processor(SimpleSpanProcessor(OpenInferenceExporter(sink)))
    tracer = Tracer()
    tracer.tracer = provider.get_tracer(__name__)
    span = tracer.start_model_invoke_span([], model_id="model", custom_trace_attributes={
        "workflow.operation.name": "workflow_task"})
    span.end()
    result = sink.get_finished_spans()[0]
    assert result.attributes["openinference.span.kind"] == "LLM"
    assert result.attributes["gen_ai.operation.name"] == "chat"
    provider.shutdown()


def test_all_usage_details_and_missing_values():
    result = enrich_span(SimpleNamespace(attributes={
        "gen_ai.operation.name": "chat", "gen_ai.usage.total_tokens": 20,
        "gen_ai.usage.cache_creation.input_tokens": 0,
        "gen_ai.usage.reasoning_tokens": 4,
        "gen_ai.usage.cache_read.input_tokens": 8,
        "gen_ai.usage.input_tokens": "invalid",
    }))._attributes
    assert result["llm.token_count.prompt_details.cache_write"] == 0
    assert result["llm.token_count.completion_details.reasoning"] == 4
    assert result["llm.token_count.prompt_details.cache_read"] == 8
    assert "llm.token_count.prompt" not in result


def test_tool_classification_is_protocol_neutral():
    for tool, arguments in (("http_request", '{"url":"https://example.test"}'),
                            ("network_probe", '{"port":443}'),
                            ("read_file", '{"path":"sample.txt"}')):
        result = enrich_span(SimpleNamespace(attributes={
            "gen_ai.operation.name": "execute_tool", "gen_ai.tool.name": tool,
            "gen_ai.tool.call.arguments": arguments,
        }))._attributes
        assert result["openinference.span.kind"] == "TOOL"
        assert result["tool.name"] == tool
        assert result["tool.parameters"] == arguments


def test_both_exporters_redact_material_without_mutating_evidence():
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
    from opentelemetry.trace import Status, StatusCode

    from modules.utils.redaction import register_runtime_secret

    secret = register_runtime_secret("runtime-auth-export-secret")
    provider = TracerProvider()
    sinks = [InMemorySpanExporter(), InMemorySpanExporter()]
    for phoenix, sink in zip((False, True), sinks, strict=True):
        provider.add_span_processor(SimpleSpanProcessor(OpenInferenceExporter(sink, phoenix=phoenix)))
    with provider.get_tracer(__name__).start_as_current_span(f"crawl {secret}") as span:
        span.set_attribute("gen_ai.operation.name", "chat")
        span.set_attribute("gen_ai.usage.input_tokens", 10)
        span.set_attribute("gen_ai.tool.call.arguments", '{"headers":{"X-Session":"' + secret + '"}}')
        span.add_event("exception", {"exception.message": secret})
        span.set_status(Status(StatusCode.ERROR, secret))
    assert secret in span.attributes["gen_ai.tool.call.arguments"]
    for sink in sinks:
        exported = sink.get_finished_spans()[0]
        assert secret not in exported.to_json()
        assert exported.attributes["llm.token_count.prompt"] == 10
        assert exported.status.status_code == StatusCode.ERROR
    provider.shutdown()
