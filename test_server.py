"""Compares the `rejected` rules with a real API server. Needs docker and kubectl. Run: python test_server.py"""
import copy
import os
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor

import yaml

import manifestproof as rp

IMAGE = os.environ.get("MANIFESTPROOF_TEST_IMAGE", "rancher/k3s:v1.34.2-k3s1")
POD = {"metadata": {"labels": {"app": "x", "tier": "a"}}, "spec": {"containers": [{"name": "c", "image": "nginx:1"}]}}
JOB_POD = {"metadata": {"labels": {"app": "x"}}, "spec": {"restartPolicy": "Never", "containers": [{"name": "c", "image": "nginx:1"}]}}
VCT = {"metadata": {"name": "data"}, "spec": {"accessModes": ["ReadWriteOnce"], "resources": {"requests": {"storage": "1Gi"}}}}
SCHEMA = {"openAPIV3Schema": {"type": "object", "x-kubernetes-preserve-unknown-fields": True}}
SEL = {"matchLabels": {"app": "x"}}


def obj(api, kind, **rest):
    return {"apiVersion": api, "kind": kind, "metadata": {"name": "NAME"}, **rest}


BASE = {
    "deploy": obj("apps/v1", "Deployment", spec={"replicas": 0, "selector": SEL, "template": POD}),
    "ds": obj("apps/v1", "DaemonSet", spec={"selector": SEL, "template": POD}),
    "rs": obj("apps/v1", "ReplicaSet", spec={"replicas": 0, "selector": SEL, "template": POD}),
    "sts": obj("apps/v1", "StatefulSet", spec={"replicas": 0, "serviceName": "s", "selector": SEL, "template": POD, "volumeClaimTemplates": [VCT]}),
    "job": obj("batch/v1", "Job", spec={"completions": 2, "parallelism": 2, "template": JOB_POD}),
    "ijob": obj("batch/v1", "Job", spec={"completions": 2, "parallelism": 2, "completionMode": "Indexed", "template": JOB_POD}),
    "sjob": obj("batch/v1", "Job", spec={"suspend": True, "template": JOB_POD}),
    "cron": obj("batch/v1", "CronJob", spec={"schedule": "0 0 1 1 *", "jobTemplate": {"spec": {"template": JOB_POD}}}),
    "svc": obj("v1", "Service", spec={"selector": {"app": "x"}, "ports": [{"port": 80}]}),
    "headless": obj("v1", "Service", spec={"clusterIP": "None", "selector": {"app": "x"}, "ports": [{"port": 80}]}),
    "extname": obj("v1", "Service", spec={"type": "ExternalName", "externalName": "a.example"}),
    "pvc": obj("v1", "PersistentVolumeClaim", spec={"storageClassName": "slow", "accessModes": ["ReadWriteOnce"], "resources": {"requests": {"storage": "2Gi"}}}),
    "pv": obj("v1", "PersistentVolume", spec={"capacity": {"storage": "1Gi"}, "accessModes": ["ReadWriteOnce"], "storageClassName": "slow", "hostPath": {"path": "/a"}}),
    "rb": obj("rbac.authorization.k8s.io/v1", "RoleBinding", roleRef={"kind": "Role", "name": "a"}, subjects=[{"kind": "ServiceAccount", "name": "a", "namespace": "default"}]),
    "crb": obj("rbac.authorization.k8s.io/v1", "ClusterRoleBinding", roleRef={"kind": "ClusterRole", "name": "a", "apiGroup": "rbac.authorization.k8s.io"}),
    "cm": obj("v1", "ConfigMap", data={"a": "1"}),
    "icm": obj("v1", "ConfigMap", data={"a": "1"}, immutable=True),
    "secret": obj("v1", "Secret", type="Opaque", stringData={"a": "1"}),
    "sc": obj("storage.k8s.io/v1", "StorageClass", provisioner="x/y", parameters={"a": "1"}),
    "pc": obj("scheduling.k8s.io/v1", "PriorityClass", value=5),
    "ic": obj("networking.k8s.io/v1", "IngressClass", spec={"controller": "x.io/a"}),
    "pdb": obj("policy/v1", "PodDisruptionBudget", spec={"minAvailable": 1, "selector": SEL}),
    "np": obj("networking.k8s.io/v1", "NetworkPolicy", spec={"podSelector": SEL}),
}
GONE = object()
# base, path, new value
CASES = [
    ("deploy", "spec.selector.matchLabels.tier", "a"), ("deploy", "spec.template.metadata.labels.tier", "b"), ("deploy", "spec.template.metadata.labels.app", "z"),
    ("deploy", "spec.strategy", {"type": "Recreate"}), ("deploy", "spec.replicas", 1), ("deploy", "spec.minReadySeconds", 3),
    ("ds", "spec.selector.matchLabels.tier", "a"), ("ds", "spec.updateStrategy", {"type": "OnDelete"}), ("rs", "spec.selector.matchLabels.tier", "a"),
    ("sts", "spec.selector.matchLabels.tier", "a"), ("sts", "spec.serviceName", "t"), ("sts", "spec.serviceName", GONE), ("sts", "spec.podManagementPolicy", "Parallel"),
    ("sts", "spec.podManagementPolicy", "OrderedReady"), ("sts", "spec.updateStrategy", {"type": "OnDelete"}), ("sts", "spec.minReadySeconds", 4),
    ("sts", "spec.updateStrategy", {"type": "OnDelete", "rollingUpdate": None}), ("sts", "spec.updateStrategy", {"type": "RollingUpdate", "rollingUpdate": {"partition": 1}}),
    ("sts", "spec.revisionHistoryLimit", 3), ("sts", "spec.persistentVolumeClaimRetentionPolicy", {"whenDeleted": "Delete", "whenScaled": "Retain"}),
    ("sts", "spec.ordinals", {"start": 3}), ("sts", "spec.template.metadata.labels.tier", "b"), ("sts", "spec.volumeClaimTemplates", GONE),
    ("sts", "spec.volumeClaimTemplates.0.spec.resources.requests.storage", "2Gi"), ("sts", "spec.volumeClaimTemplates.0.spec.resources.requests.storage", "1024Mi"),
    ("sts", "spec.volumeClaimTemplates.0.metadata.name", "other"), ("sts", "spec.volumeClaimTemplates.0.metadata.labels", {"v": "2"}),
    ("sts", "spec.volumeClaimTemplates.0.metadata.annotations", {"v": "2"}), ("sts", "spec.volumeClaimTemplates.0.metadata.annotations", {}),
    ("sts", "spec.volumeClaimTemplates.0.spec.volumeMode", "Filesystem"), ("sts", "spec.volumeClaimTemplates.0.spec.storageClassName", "fast"),
    ("sts", "spec.volumeClaimTemplates.0.apiVersion", "v1"), ("sts", "spec.volumeClaimTemplates.0.metadata.creationTimestamp", None),
    ("job", "spec.template.spec.containers.0.image", "nginx:2"), ("job", "spec.parallelism", 1), ("job", "spec.completions", 3), ("job", "spec.backoffLimit", 1),
    ("job", "spec.activeDeadlineSeconds", 9), ("job", "spec.ttlSecondsAfterFinished", 9), ("job", "spec.completionMode", "Indexed"), ("job", "spec.completionMode", "NonIndexed"),
    ("job", "spec.suspend", True), ("job", "spec.template.metadata.labels.v", "2"), ("ijob", "spec.completions", 3), ("ijob", "BOTH", 3),
    ("sjob", "spec.template.spec.containers.0.image", "nginx:2"), ("sjob", "spec.template.metadata.labels.v", "2"), ("sjob", "spec.template.spec.nodeSelector", {"a": "b"}), ("sjob", "spec.suspend", False), ("sjob", "spec.template.spec.tolerations", [{"operator": "Exists"}]),
    ("sjob", "spec.completions", 3), ("sjob", "spec.template.spec.priorityClassName", "system-node-critical"),
    ("cron", "spec.jobTemplate.spec.template.spec.containers.0.image", "nginx:2"), ("cron", "spec.schedule", "1 0 1 1 *"),
    ("svc", "spec.clusterIP", "None"), ("svc", "spec.clusterIP", "10.43.200.200"), ("svc", "spec.type", "NodePort"), ("svc", "spec.type", "LoadBalancer"),
    ("svc", "spec.selector.app", "z"), ("svc", "spec.ports.0.port", 81), ("svc", "spec.sessionAffinity", "ClientIP"), ("headless", "spec.clusterIP", GONE),
    ("headless", "spec.clusterIP", "10.43.200.201"), ("headless", "spec.publishNotReadyAddresses", True), ("extname", "spec", {"ports": [{"port": 80}]}),
    ("svc", "spec", {"type": "ExternalName", "externalName": "a.example"}), ("headless", "spec", {"type": "ExternalName", "externalName": "a.example"}),
    ("headless", "spec.type", "NodePort"), ("headless", "spec.type", "LoadBalancer"), ("svc", "spec.clusterIP", ""), ("svc", "spec.ipFamilyPolicy", "SingleStack"),
    ("svc", "spec.ipFamilies", ["IPv4"]), ("svc", "spec.internalTrafficPolicy", "Local"),
    ("svc", "spec.ports.0.targetPort", "web"),
    ("pvc", "spec.resources.requests.storage", "1Gi"), ("pvc", "spec.resources.requests.storage", "2048Mi"), ("pvc", "spec.accessModes", ["ReadWriteMany"]),
    ("pvc", "spec.storageClassName", "fast"), ("pvc", "spec.volumeMode", "Block"), ("pvc", "spec.volumeMode", "Filesystem"), ("pvc", "spec.volumeName", "v"),
    ("pvc", "metadata.labels", {"a": "b"}), ("pv", "spec.hostPath.path", "/b"), ("pv", "spec.capacity.storage", "2Gi"),
    ("pv", "spec.persistentVolumeReclaimPolicy", "Delete"), ("pv", "spec.storageClassName", "fast"), ("pv", "spec.accessModes", ["ReadWriteMany"]), ("pv", "spec.volumeMode", "Block"),
    ("rb", "roleRef.name", "b"), ("rb", "roleRef.kind", "ClusterRole"), ("rb", "roleRef.apiGroup", "rbac.authorization.k8s.io"), ("rb", "subjects", []), ("crb", "roleRef.name", "b"),
    ("cm", "data.a", "2"), ("cm", "immutable", True), ("icm", "data.a", "2"), ("icm", "immutable", GONE), ("icm", "metadata.labels", {"a": "b"}),
    ("secret", "type", "example.com/x"), ("secret", "stringData.a", "2"),
    ("sc", "provisioner", "x/z"), ("sc", "parameters.a", "2"), ("sc", "reclaimPolicy", "Retain"), ("sc", "reclaimPolicy", "Delete"), ("sc", "volumeBindingMode", "WaitForFirstConsumer"),
    ("sc", "allowVolumeExpansion", True), ("sc", "mountOptions", ["ro"]), ("sc", "allowedTopologies", [{"matchLabelExpressions": [{"key": "a", "values": ["b"]}]}]),
    ("pc", "value", 6), ("pc", "preemptionPolicy", "Never"), ("pc", "description", "d"), ("pc", "globalDefault", False),
    ("ic", "spec.controller", "x.io/b"), ("pdb", "spec.minAvailable", 2), ("pdb", "spec.selector.matchLabels.app", "z"), ("np", "spec.podSelector.matchLabels.app", "z"),
    ("crd", "spec.scope", "Cluster"), ("crd", "VERSIONS", None), ("crd", "spec.names.shortNames", ["zz"]), ("crd", "spec.names.kind", "Other"), ("crd", "spec.names.listKind", "OtherList"), ("crd", "spec.names.singular", "zzz"),
    ("deploy", "spec.template.spec.volumes", [{"name": "a", "emptyDir": {}}]), ("deploy", "spec.strategy", {"type": "RollingUpdate", "rollingUpdate": {"maxSurge": 0, "maxUnavailable": 1}}),
    ("ds", "spec.template.metadata.labels.tier", "b"), ("rs", "spec.template.metadata.labels.tier", "b"), ("job", "spec.manualSelector", True),
    ("job", "spec.podReplacementPolicy", "Failed"), ("job", "spec.podFailurePolicy", {"rules": [{"action": "Ignore", "onPodConditions": [{"type": "DisruptionTarget"}]}]}),
    ("job", "spec.template.spec.nodeSelector", {"a": "b"}), ("job", "spec.template.spec.terminationGracePeriodSeconds", 30), ("job", "spec.template.spec.containers.0.imagePullPolicy", "IfNotPresent"),
    ("job", "spec.completions", GONE), ("job", "spec.parallelism", GONE), ("pvc", "spec.accessModes", ["ReadWriteOnce"]),
    ("pvc", "spec.storageClassName", GONE), ("pvc", "spec.dataSource", {"kind": "PersistentVolumeClaim", "name": "o"}), ("pv", "spec.mountOptions", ["ro"]), ("pv", "spec.claimRef", {"name": "a", "namespace": "default"}),
    ("rb", "roleRef.apiGroup", ""), ("job", "spec.template.spec.containers.0.imagePullPolicy", "Always"), ("job", "spec.template.spec.dnsPolicy", "ClusterFirst"), ("job", "spec.template.spec.containers.0.terminationMessagePath", "/dev/termination-log"), ("job", "spec.template.spec.serviceAccountName", "default"), ("job", "spec.template.spec.hostNetwork", False), ("secret", "immutable", True), ("cm", "binaryData", {"b": "YQ=="}), ("ic", "spec.parameters", {"kind": "a", "name": "b", "apiGroup": "c"}),
]


def crd(name):
    return {"apiVersion": "apiextensions.k8s.io/v1", "kind": "CustomResourceDefinition", "metadata": {"name": f"{name}s.example.com"},
            "spec": {"group": "example.com", "scope": "Namespaced", "names": {"plural": f"{name}s", "singular": name, "kind": name.capitalize(), "listKind": name.capitalize() + "List"},
                     "versions": [{"name": "v1", "served": True, "storage": True, "schema": SCHEMA}]}}


def build(number, base, path, value):
    name = f"case{number}"
    old = crd(name) if base == "crd" else copy.deepcopy(BASE[base])
    if base != "crd":
        old["metadata"]["name"] = name
    new = copy.deepcopy(old)
    if path == "BOTH":
        new["spec"].update(completions=value, parallelism=value)
    elif path == "VERSIONS":
        new["spec"]["versions"] = [{"name": "v2", "served": True, "storage": True, "schema": SCHEMA}]
    else:
        *parents, last = path.split(".")
        spot = new
        for p in parents:
            spot = spot[int(p)] if p.isdigit() else spot.setdefault(p, {})
        if value is GONE:
            spot.pop(last)
        else:
            spot[last] = value
    return old, new


def main():
    folder = tempfile.mkdtemp(prefix="manifestproof-test-")
    config = os.path.join(folder, "config")
    box = subprocess.run(["docker", "run", "-d", "--rm", "--privileged", "-p", "127.0.0.1::6443", IMAGE, "server", "--disable-agent", "--disable=traefik,metrics-server,local-storage,coredns,servicelb"],
                         check=True, capture_output=True, text=True).stdout.strip()

    def kubectl(*args, stdin=None):
        return subprocess.run(["kubectl", "--kubeconfig", config, *args], input=stdin, capture_output=True, text=True)

    def one(item):
        number, (base, path, value) = item
        old, new = build(number, base, path, value)
        first = kubectl("apply", "-f", "-", stdin=yaml.safe_dump(old))
        if first.returncode:
            return f"{base} {path}: the first version was refused: {first.stderr[:200]}"
        if base == "crd":
            kubectl("wait", "--for=condition=Established", "crd", old["metadata"]["name"], "--timeout=20s")
        second = kubectl("apply", "--dry-run=server", "-f", "-", stdin=yaml.safe_dump(new))
        findings = rp.compare(rp.parse(yaml.safe_dump(old)), rp.parse(yaml.safe_dump(new)))
        ours = [f["message"] for f in findings if f["code"] == "rejected"]
        if bool(second.returncode) != bool(ours):
            shown = "removed" if value is GONE else value
            return f"{base} {path}={shown}: server {'refuses: ' + second.stderr.strip()[-260:] if second.returncode else 'accepts'}, manifestproof says {ours}"

    try:
        port = subprocess.run(["docker", "port", box, "6443"], check=True, capture_output=True, text=True).stdout.strip().rpartition(":")[2]
        for _ in range(60):
            text = subprocess.run(["docker", "exec", box, "cat", "/etc/rancher/k3s/k3s.yaml"], capture_output=True, text=True).stdout
            if text:
                with open(config, "w") as f:
                    f.write(text.replace(":6443", f":{port}"))
                if kubectl("get", "serviceaccount", "default").returncode == 0:
                    break
            time.sleep(1)
        with ThreadPoolExecutor(8) as pool:
            wrong = [r for r in pool.map(one, enumerate(CASES)) if r]
    finally:
        subprocess.run(["docker", "rm", "-f", box], capture_output=True)
    print("\n".join(wrong + [f"{len(CASES) - len(wrong)} of {len(CASES)} changes: same answer as the API server"]))
    return bool(wrong)


if __name__ == "__main__":
    sys.exit(main())
