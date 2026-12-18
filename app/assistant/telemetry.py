"""Traces da aplicação, exportados por OTLP/HTTP."""

from opentelemetry import trace
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor

from . import config


def setup() -> None:
    resource = Resource.create({"service.name": config.OTEL_SERVICE_NAME,
                                "deployment.environment.name": config.APP_ENV})
    provider = TracerProvider(resource=resource)
    exporter = OTLPSpanExporter(endpoint=f"{config.OTEL_EXPORTER_OTLP_ENDPOINT}/v1/traces")
    provider.add_span_processor(BatchSpanProcessor(exporter, schedule_delay_millis=1000))
    trace.set_tracer_provider(provider)


tracer = trace.get_tracer("assistant")


def captures_content() -> bool:
    """Política de captura de conteúdo do trace, decidida numa configuração só (APP_ENV).

    Em `production` nenhum conteúdo (pergunta, mensagens enviadas ao modelo,
    resposta) vai para o trace. Em `development` as mensagens (system e user) são
    capturadas para o suporte investigar — a pergunta e a resposta também podem ir.

    A redação de CPF e salários fica no Collector (otel/otel-collector-config.yaml)
    e vale em qualquer ambiente, independentemente desta decisão.
    """
    return config.APP_ENV == "development"
