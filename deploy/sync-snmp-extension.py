#!/usr/bin/env python3
"""Point the Dynatrace SNMP extension at the current TinyCars device pod IPs.

Run after installing or restarting simulator pods. Requires kubectl and dtctl
with a context permitted to read and update extension configurations.
"""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
import time

EXTENSION = "com.dynatrace.extension.snmp-generic-device"
CONTEXT = os.environ.get("DTCTL_CONTEXT", "oneahead-tj-write")
CONFIGS = {
    "boston": "f9f6b62d-ce56-3212-8154-15130da7c5e1",
    "chicago": "5d6a90e5-c882-328f-94cb-c13cd4430129",
    "london": "4c38ce5f-239c-3b5f-a567-58d6e27379da",
}
DEVICES = (
    "router-01", "switch-01", "ap-01", "firewall-01", "server-01",
    "pos-01", "pos-02", "handheld-01", "handheld-02",
)


def output(*args: str) -> str:
    return subprocess.check_output(args, text=True)


def main() -> None:
    pods = json.loads(output("kubectl", "-n", "tinycars", "get", "pods", "-l", "app.kubernetes.io/name=network-simulator", "-o", "json"))["items"]
    addresses: dict[str, str] = {}
    for pod in pods:
        name = pod["metadata"]["labels"].get("tinycars.io/device")
        if not name:
            continue
        ready = any(c.get("type") == "Ready" and c.get("status") == "True" for c in pod["status"].get("conditions", []))
        if ready and pod["status"].get("podIP"):
            addresses[name] = pod["status"]["podIP"]

    expected = {f"{site}-{device}" for site in CONFIGS for device in DEVICES}
    missing = expected - addresses.keys()
    if missing:
        raise SystemExit(f"Device pods are not ready: {', '.join(sorted(missing))}")
    if len(set(addresses.values())) != len(expected):
        raise SystemExit("Device pod IPs are not unique")

    for site, config_id in CONFIGS.items():
        config = json.loads(output("dtctl", "get", "extension-config", EXTENSION, "--config-id", config_id, "--context", CONTEXT, "--no-agent", "-o", "json"))
        devices = config["value"]["snmp"]["devices"]
        if len(devices) != len(DEVICES):
            raise SystemExit(f"Unexpected device count in {site} config")
        changes = 0
        for index, name in enumerate(DEVICES):
            endpoint = devices[index]
            target = addresses[f"{site}-{name}"]
            if endpoint["ip"] != target or endpoint["port"] != 1161 + index:
                endpoint["ip"] = target
                endpoint["port"] = 1161 + index
                changes += 1
        if not changes:
            print(f"{site}: already current")
            continue
        with tempfile.NamedTemporaryFile(mode="w", suffix=".json", delete=False) as temp:
            os.chmod(temp.name, 0o600)
            json.dump(config, temp)
            path = temp.name
        try:
            subprocess.run(("dtctl", "apply", "extension-config", EXTENSION, "-f", path, "--context", CONTEXT), check=True)
        finally:
            os.unlink(path)
        print(f"{site}: updated {changes} endpoints")

    # Native CPU series need the Classic network entity ID as a metric dimension.
    # A pod replacement changes its IP and therefore that ID. Wait for the
    # extension's next poll before publishing the new map for network-poller.
    query = ('smartscapeNodes "EXT_NETWORK_DEVICE" '
             '| filter `primary_tags.app` == "tinycars" '
             '| fields name, id_classic, `snmp.ip`')
    mapping = {}
    for attempt in range(36):
        records = json.loads(output("dtctl", "query", query, "--context", CONTEXT, "--no-agent", "-o", "json"))["records"]
        mapping = {row["name"]: {"ip": row["snmp.ip"], "classic_id": row["id_classic"]}
                   for row in records if row.get("name") in expected and row.get("id_classic") and row.get("snmp.ip")}
        if len(mapping) == len(expected) and all(mapping[name]["ip"] == addresses[name] for name in expected):
            break
        if attempt == 35:
            raise SystemExit("Dynatrace has not reported all current device pod IPs; run this script again after the next SNMP poll")
        time.sleep(10)

    configmap = {"apiVersion": "v1", "kind": "ConfigMap",
                 "metadata": {"name": "tinycars-network-entity-map", "namespace": "tinycars",
                              "labels": {"app.kubernetes.io/part-of": "tinycars"}},
                 "data": {"entities.json": json.dumps(mapping, sort_keys=True)}}
    subprocess.run(("kubectl", "apply", "-f", "-"), input=json.dumps(configmap), text=True, check=True)
    print(f"published {len(mapping)} Classic network entity IDs for CPU metrics")


if __name__ == "__main__":
    main()
