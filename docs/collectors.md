# Collector options

TinyCars exports standard OpenTelemetry data and supports three explicit
collector modes. The application images are identical in every mode.

| Mode | Instrumentation | OTLP receiver | EKS command |
|---|---|---|---|
| `dynatrace` | Dynatrace Application Monitoring | DynaKube `telemetry-ingest` | `COLLECTOR_MODE=dynatrace ./deploy-eks.sh` |
| `bindplane` | OpenTelemetry Operator | Bindplane collector Service | `COLLECTOR_MODE=bindplane OTLP_ENDPOINT=http://<svc>.<ns>.svc.cluster.local:4318 ./deploy-eks.sh` |
| `otel` | OpenTelemetry Operator | Any OTLP-compatible collector | `COLLECTOR_MODE=otel OTLP_ENDPOINT=http://<svc>.<ns>.svc.cluster.local:4318 ./deploy-eks.sh` |

`dynatrace` is the default for the existing demo cluster. Bindplane and generic
OTel modes require the OpenTelemetry Operator and an existing collector
Service. The deployment script checks both requirements before building images.

## Bindplane

Install the Kubernetes collector from the Bindplane project's **Install
Collectors** page, then locate its OTLP/HTTP Service:

```bash
kubectl get svc -A | grep -i -E 'bindplane|observiq'
```

Deploy TinyCars with the resulting cluster-local endpoint:

```bash
COLLECTOR_MODE=bindplane \
OTLP_ENDPOINT=http://bindplane-node-agent.bindplane-agent.svc.cluster.local:4318 \
./deploy-eks.sh
```

The Bindplane project secret belongs only in the collector installation
manifest. TinyCars does not need or store it.

## Generic OpenTelemetry Collector

Install the OpenTelemetry Operator and a collector using the official charts:

```bash
helm repo add open-telemetry https://open-telemetry.github.io/opentelemetry-helm-charts
helm repo update
helm upgrade --install opentelemetry-operator open-telemetry/opentelemetry-operator \
  --namespace opentelemetry-operator-system --create-namespace \
  --set manager.collectorImage.repository=otel/opentelemetry-collector-k8s
```

After creating an OTLP collector Service, deploy with its endpoint:

```bash
COLLECTOR_MODE=otel \
OTLP_ENDPOINT=http://otel-collector.opentelemetry.svc.cluster.local:4318 \
./deploy-eks.sh
```

## Helm without the EKS script

The chart includes overlays for each mode:

```bash
helm upgrade --install tinycars deploy/helm/tinycars -f deploy/helm/tinycars/values-bindplane.yaml
helm upgrade --install tinycars deploy/helm/tinycars -f deploy/helm/tinycars/values-otel.yaml
helm upgrade --install tinycars deploy/helm/tinycars -f deploy/helm/tinycars/values-dynatrace.yaml
```

Override `otel.endpoint` for the actual Service name. Do not enable Dynatrace
and OpenTelemetry language injection on the same pods; the EKS script removes
the DynaKube namespace label when switching to Bindplane or generic OTel mode.

## Dynatrace, Grafana, or both

TinyCars application telemetry and the `network-poller` metrics use OTLP. Point
`COLLECTOR_MODE=otel` at a Collector Service, then configure that Collector's
exporters for the destination:

| Destination | Collector exporters |
| --- | --- |
| Dynatrace | `otlphttp/dynatrace` |
| Grafana Cloud | `otlphttp/grafana` |
| Both | Both exporters in each signal pipeline |

[`deploy/otel/collector-dual.yaml`](../deploy/otel/collector-dual.yaml) is a
starting Collector configuration for both. Supply the Dynatrace OTLP endpoint
and ingest token and the Grafana Cloud OTLP endpoint and Basic authorization
header as Collector environment variables or Kubernetes Secrets. Remove the
unused exporter from each pipeline for a single destination. The Collector
receives all three OTLP signals on ports 4317/4318. Set
`OTLP_ENDPOINT=http://<collector-service>:4318` when deploying TinyCars.

The **Generic network device** SNMP extension is an independent Dynatrace
integration for native network entities. It remains useful in a mixed setup;
Grafana receives the vendor-neutral `tinycars.network.*` OTLP metrics from
`network-poller`. A Grafana-only installation does not need a Dynatrace
ActiveGate. For an actual device inventory in Grafana, build panels from
`device.name`, `device.site`, and `device.type` metric labels; Grafana does
not ingest Dynatrace's Classic entity model over OTLP.

The endpoint and authentication details are in the
[Dynatrace OTLP API](https://docs.dynatrace.com/docs/ingest-from/opentelemetry-classic/otlp-api)
and [Grafana Cloud OTLP](https://grafana.com/docs/grafana-cloud/send-data/otlp/send-data-otlp/)
documentation.

[OpenDC](https://opendc.org/learn/intro) targets datacenter simulation,
[Cisco Modeling Labs](https://www.cisco.com/site/us/en/learn/training-certifications/training/modeling-labs/index.html)
targets virtual network appliances, and
[Kathará](https://github.com/KatharaFramework/Kathara) targets container network emulation. TinyCars
uses SNMP responders and explicit fault patterns to demonstrate retail
operations, so none is required for normal deployment. Add Kathará only if
packet-level routing and link failures become a scenario; use CML if running
actual network operating systems is required. OpenDC is relevant for
datacenter capacity experiments rather than this store network lab.
