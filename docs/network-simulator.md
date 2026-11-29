# TinyCars SNMP network lab

TinyCars can deploy 27 private SNMPv2 devices with the application. Each site
has nine device pods and nine device services:

| Site | Devices |
| --- | --- |
| Boston | `boston-router-01`, `boston-switch-01`, `boston-ap-01`, `boston-firewall-01`, `boston-server-01`, `boston-pos-01`, `boston-pos-02`, `boston-handheld-01`, `boston-handheld-02` |
| Chicago | `chicago-router-01`, `chicago-switch-01`, `chicago-ap-01`, `chicago-firewall-01`, `chicago-server-01`, `chicago-pos-01`, `chicago-pos-02`, `chicago-handheld-01`, `chicago-handheld-02` |
| London | `london-router-01`, `london-switch-01`, `london-ap-01`, `london-firewall-01`, `london-server-01`, `london-pos-01`, `london-pos-02`, `london-handheld-01`, `london-handheld-02` |

| Device role | SNMP profile |
| --- | --- |
| Router | Cisco IOS XE-style; GigabitEthernet interfaces |
| Firewall | Palo Alto Networks PAN-OS-style; ethernet1/x interfaces |
| Wireless AP | Cisco Meraki MR-style |
| Handheld | Android scanner |
| Server and POS | Linux |

Each simulated device has its own pod IP, so Dynatrace can identify it as a
separate classic network entity. Each device also has a ClusterIP service on
UDP/161, stable chassis/interface MAC addresses, system
identity, location, interface state, and changing traffic counters. The
services are intentionally private; do not expose the default SNMPv2 community
to the internet.

The EKS demo uses three `c6a.large` workers to leave room for 27 device pods
and the application pods. The third worker and host-based ActiveGate add AWS
compute cost while running.

The server, POS terminals, and handhelds are simulated SNMP endpoints, not
separate application containers or real payment devices.

## Site profiles and network issues

| Site | Normal traffic | Simulated issue |
| --- | --- | --- |
| Boston | Downtown sales; moderate traffic | `boston-pos-02` wired `eth0` is administratively up but operationally down. Its Wi-Fi backup stays up. |
| Chicago | Regional hub; busiest site | `chicago-firewall-01` WAN runs near capacity with rising packet discards and errors; CPU varies between 86% and 96%. |
| London | Flagship store; lighter traffic | `london-ap-01` operations Wi-Fi and `london-handheld-02` report rising wireless errors and discards. |

The admin panel's **Network** problem-pattern group controls these issues live.
Toggle a site's pattern and choose level 1–5; that site's SNMP simulators
reload their records within a few seconds. Turning it off restores the healthy
baseline. The 24-hour random-problems schedule includes these patterns. State
lives in Redis along with the application patterns. If Redis is unavailable,
`networkSimulator.faultsEnabled` supplies the fallback baseline (default false).
The issues are SNMP telemetry simulations;
they do not inject packet loss into the storefront's real network traffic.

Poll `ifOperStatus` (`1.3.6.1.2.1.2.2.1.8`), IF-MIB discards/errors
(`1.3.6.1.2.1.2.2.1.13`, `.14`, `.19`, `.20`), 64-bit octets
(`1.3.6.1.2.1.31.1.1.1.6`, `.10`), and CPU
(`1.3.6.1.2.1.25.3.3.1.2`) to see the scenarios.

## Deploy

`deploy-eks.sh` enables the simulator automatically. For a direct Helm install:

```bash
helm upgrade --install tinycars deploy/helm/tinycars \
  --namespace tinycars \
  --set networkSimulator.enabled=true \
  --set-string networkSimulator.community='<private-community>'
```

Build and push `tinycars-network-sim` alongside the application images with
`deploy/build-push.sh`.

## Verify in Kubernetes

```bash
kubectl -n tinycars get deploy -l app.kubernetes.io/name=network-simulator
kubectl -n tinycars get svc -l app.kubernetes.io/name=network-simulator
```

The simulator image includes PySNMP, so a responder can also be queried from
inside the pod. The standard identity OID is `1.3.6.1.2.1.1.5.0` (`sysName`).

## Dynatrace requirements

### In-cluster OTLP polling

On the TinyCars EKS deployment, `network-poller` reads the 27 private SNMP
services and sends device and interface metrics to the configured OTLP endpoint.
Each series includes `tinycars.app=tinycars`, `device.name`, `device.site`,
`device.type`, `device.address`, `device.description`, `device.location`, and
`device.contact`; interface series also include `if.name`. The poller checks
`sysName` and the TinyCars description before accepting a device. Metrics use
the `tinycars.network.*` namespace and include device availability and CPU,
interface operational status, per-second errors/discards, and throughput.
Throughput uses 64-bit IF-MIB counters to handle the high-volume WAN scenario.
The same poll snapshot powers **Operations → Network** on the TinyCars site,
where staff can see all 27 devices, 60 interfaces, current status, traffic,
and fault indicators. This site view is independent of native Dynatrace
network-device entities.

Enable with `networkPoller.enabled=true` when `networkSimulator.enabled=true`.
The endpoint defaults to the chart's `otel.endpoint` plus `/v1/metrics`.
This provides Dynatrace metrics with TinyCars metadata without an extension
runner. By itself it does **not** create native `EXT_NETWORK_DEVICE` Smartscape
nodes; enable one of the topology paths below to populate the native inventory.
These OTLP series are available in DQL and charts by their
`tinycars.network.*` metric keys. They do not populate **Infrastructure &
Operations > Network devices** or the device screens in **Apps**. Those screens
require the native network Smartscape nodes from an extension or integration.

The [network-failures.dql](../deploy/dynatrace/network-failures.dql) query is
ready for a single record-based Dynatrace anomaly detector. It returns one
row per failing interface and uses the stable `device.name` plus `if.name` as
alert identity. Use `dt.alert_group=tinycars-network` and event type
`CUSTOM_ALERT` when creating the detector. A detector is a separate Dynatrace
configuration: metric ingestion alone does not open a Davis problem.
The [Settings API payload](../deploy/dynatrace/network-failures-detector.json)
is prepared alongside the query. It needs `settings:objects:write`,
`settings:schemas:read`, `storage:metrics:read`, and detector execution
permission on the target environment before it can be applied.

### Direct Smartscape topology from EKS

The poller can send `EXT_NETWORK_DEVICE` and `EXT_NETWORK_INTERFACE` upserts
directly to Dynatrace's Smartscape events ingest endpoint. It uses the first
SNMP interface MAC as the stable device identity, interface name plus device
MAC as the interface identity, and a `belongs_to` edge between them. This path
does not need an ActiveGate extension. Supply a token with
`openpipeline:events.smartscape:ingest` (platform token) or
`openpipeline.events_smartscape` (classic token) through a Kubernetes Secret
with key `token`, then set these Helm values:

```yaml
networkPoller:
  smartscapeIngest:
    endpoint: https://tjl16204.live.dynatrace.com/platform/ingest/v1/smartscape.events
    tokenSecretName: tinycars-smartscape-ingest
```

The token also needs access to the `tjl16204` environment. The poller retries
on its next 30-second cycle if ingest fails. Verify with
`smartscapeNodes EXT_NETWORK_DEVICE | filter contains(name, "boston-")`.
The node events include the standard `chassis_mac`, `snmp.ip`, `fqdn`, and
`contact` fields, so the network device inventory can identify each device.
If the DQL returns devices but Infrastructure & Operations → Network devices
is empty, use the Smartscape Explorer view, clear its segment and device filters,
and check that the signed-in user has `storage:smartscape:read` and the app's
other required Grail read permissions. Explorer Classic reads classic entities;
direct Smartscape event ingestion does not create those entities.
This direct path creates the inventory nodes and relationships; the existing
`tinycars.network.*` metrics remain custom metrics and are not automatically
linked to the native device chart dimensions.

### Native network device extension

The EKS lab uses one host-based Environment ActiveGate in the TinyCars VPC,
created by `deploy/cloudformation/tinycars-snmp-activegate.yaml`. Its group is
`tinycars-snmp`. The **Generic network device** extension
(`com.dynatrace.extension.snmp-generic-device`, version 3.1.5) has three
monitoring configurations: Boston, Chicago, and London. Each configuration
polls nine private device pod IPs and includes the `Interfaces`
and `Interfaces 64-bit` feature sets. The configurations tag their telemetry
with `app=tinycars` and the site name. Small SNMP bulk requests are configured
so the three-interface simulated devices respond reliably. The configuration
IDs are:

| Site | Configuration ID |
| --- | --- |
| Boston | `f9f6b62d-ce56-3212-8154-15130da7c5e1` |
| Chicago | `5d6a90e5-c882-328f-94cb-c13cd4430129` |
| London | `4c38ce5f-239c-3b5f-a567-58d6e27379da` |

For a fresh ActiveGate stack, create a short-lived Dynatrace Classic token
with `InstallerDownload`, store it in AWS Secrets Manager, and pass its ARN as
`InstallerTokenSecretArn`. Revoke the token after installation. The current
stack's bootstrap token has been revoked; replacing the instance requires a
new installer token and secret.

The extension creates native network device and interface metrics with
`dt.smartscape.ext_network_device` and `dt.smartscape.ext_network_interface`
dimensions. Each device has its own pod and IP; application telemetry continues
through OpenTelemetry. A
separate Kubernetes cluster per store is unnecessary for this lab.
Direct Smartscape event publishing from the TinyCars poller is disabled in the
EKS Helm release; the network extension now maintains those nodes.

Pod IPs change when Kubernetes replaces pods. Run
`python3 deploy/sync-snmp-extension.py` after any simulator rollout or restart;
the script reads ready pod IPs and updates the three extension configurations.
It then waits for the network entities to appear and publishes their Classic
IDs to a Kubernetes ConfigMap. The network poller uses that map to send CPU
values to the native `com.dynatrace.extension.network_device.cpu_usage` metric,
which powers the device CPU charts. The Generic network device extension does
not collect the Host Resources CPU OID itself; the poller reads that OID and
continues to export `tinycars.network.device.cpu.percent` for OTLP consumers.
It requires `kubectl` access and a `dtctl` context with extension configuration
read/write permission (default `oneahead-tj-write`, override with
`DTCTL_CONTEXT`). Automate this reconciliation for unattended operation.

The ActiveGate must have a network path to the SNMP services. A traditional
host-based Environment ActiveGate supports SNMP extensions; the containerized
ActiveGate installed by the Dynatrace Operator does not. The host-based
ActiveGate in the same VPC polls each device pod's private IP on its assigned
UDP port (`1161`–`1169`). Limit the worker security group's inbound UDP access
to the ActiveGate's security group. The SNMP auto-discovery extension can find
devices but does not replace the Generic network device extension's metrics.

The admin toggle changes SNMP responses, but a Dynatrace problem requires a
working SNMP poller plus an alert detector for interface status, error/discard
rates, or CPU. Check those two stages if no Dynatrace problem appears.

Required platform-token scopes are:

- `extensions:definitions:read` and `extensions:definitions:write`
- `extensions:configurations:read` and `extensions:configurations:write`

Keep the community in Dynatrace's credential vault for non-demo environments.
