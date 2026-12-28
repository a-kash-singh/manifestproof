"""manifestproof: tells what a Kubernetes upgrade will do, from the old and the new manifests."""
import argparse
import json
import math
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import yaml

Loader = getattr(yaml, "CSafeLoader", yaml.SafeLoader)
LEVELS = ("error", "warning", "info")
ROLLING = ("Deployment", "StatefulSet", "DaemonSet", "Rollout")
MOVED = {"Ingress": "networking.k8s.io", "NetworkPolicy": "networking.k8s.io", "PodSecurityPolicy": "policy"}  # from the group extensions, others to apps
HOOKS = ("helm.sh/hook", "argocd.argoproj.io/hook")


class Failure(Exception):
    """A problem with the input, shown without a traceback."""


# ---------------------------------------------------------------- reading


class Obj:
    def __init__(self, doc, namespace):
        meta = doc.get("metadata") or {}
        self.doc, self.kind, self.name = doc, doc["kind"], str(meta.get("name") or meta.get("generateName") or "")
        self.group = doc["apiVersion"].rpartition("/")[0]
        if self.group == "extensions":
            self.group = MOVED.get(self.kind, "apps")
        self.ns = meta.get("namespace") or namespace
        self.key = (self.group, self.kind, self.ns, self.name)
        self.annotations = meta.get("annotations") or {}
        self.spec = doc.get("spec") or {}

    def __str__(self):
        return f"{self.kind}/{self.name}"

    @property
    def hook(self):
        return any(a in self.annotations for a in HOOKS)

    @property
    def kept(self):
        """The object stays in the cluster when it leaves the manifests."""
        options = str(self.annotations.get("argocd.argoproj.io/sync-options", ""))
        return self.annotations.get("helm.sh/resource-policy") == "keep" or "Prune=false" in options

    @property
    def template(self):
        if self.kind == "Pod":
            return self.doc
        spec = (self.spec.get("jobTemplate") or {}).get("spec") or {} if self.kind == "CronJob" else self.spec
        return (spec.get("template") or {}) if self.kind in ROLLING + ("ReplicaSet", "Job", "CronJob") else {}

    @property
    def pod(self):
        return self.template.get("spec") or {}

    @property
    def labels(self):
        return (self.template.get("metadata") or {}).get("labels") or {}

    @property
    def data(self):
        """Contents of a ConfigMap or Secret."""
        return {**(self.doc.get("binaryData") or {}), **(self.doc.get("data") or {}), **(self.doc.get("stringData") or {})}


def parse(text, namespace="default", source="input"):
    objects = {}
    try:
        docs = list(yaml.load_all(text, Loader))
    except yaml.YAMLError as e:
        raise Failure(f"{source} is not valid YAML: {e}")
    while docs:
        doc = docs.pop(0)
        if not isinstance(doc, dict) or not isinstance(doc.get("kind"), str) or not isinstance(doc.get("apiVersion"), str):
            continue
        if doc["kind"].endswith("List") and isinstance(doc.get("items"), list):
            docs = doc["items"] + docs
            continue
        obj = Obj(doc, namespace)
        if obj.name and obj.annotations.get("helm.sh/hook") != "crd-install":  # Helm 3 and later ignore these
            objects[obj.key] = obj
    return objects


# ---------------------------------------------------------------- helpers


def quantity(value):
    m = re.fullmatch(r"([+-]?[\d.]+(?:[eE][+-]?\d+)?)(m|k|[KMGTPE]i?|)", str(value))
    if not m:
        return value
    unit = m[2]
    scale = 1024 ** ("KMGTPE".index(unit[0]) + 1) if unit.endswith("i") else {"": 1, "m": 0.001, "k": 1e3}.get(unit) or 1000 ** ("KMGTPE".index(unit) + 1)
    return float(m[1]) * scale


def matches(selector, labels):
    """A label selector, or the plain map of a Service."""
    if "matchLabels" not in selector and "matchExpressions" not in selector:
        return all(labels.get(k) == v for k, v in selector.items())
    if any(labels.get(k) != v for k, v in (selector.get("matchLabels") or {}).items()):
        return False
    for e in selector.get("matchExpressions") or []:
        key, op, values = e.get("key"), e.get("operator"), e.get("values") or []
        ok = {"In": key in labels and labels[key] in values, "NotIn": labels.get(key) not in values,
              "Exists": key in labels, "DoesNotExist": key not in labels}.get(op, True)
        if not ok:
            return False
    return True


def changes(a, b, path=""):
    """Paths that differ between two documents. List items are paired by name when they have one."""
    if a == b or (a in (None, {}, [], "") and b in (None, {}, [], "")):
        return []
    if isinstance(a, dict) and isinstance(b, dict):
        return [p for k in sorted(set(a) | set(b), key=str) for p in changes(a.get(k), b.get(k), f"{path}.{k}".lstrip("."))]
    if isinstance(a, list) and isinstance(b, list) and all(isinstance(x, dict) and "name" in x for x in a + b):
        x, y = {i["name"]: i for i in a}, {i["name"]: i for i in b}
        return [p for n in dict.fromkeys([*x, *y]) for p in changes(x.get(n), y.get(n), f"{path}[{n}]")]
    return [path]


POD_DEFAULTS = {"terminationGracePeriodSeconds": 30, "dnsPolicy": "ClusterFirst", "schedulerName": "default-scheduler", "hostNetwork": False, "hostPID": False,
                "hostIPC": False, "enableServiceLinks": True, "shareProcessNamespace": False}
CONTAINER_DEFAULTS = {"terminationMessagePath": "/dev/termination-log", "terminationMessagePolicy": "File", "stdin": False, "tty": False}


def settled(template):
    """A pod template without the values that are the default anyway: writing them down does not restart a pod."""
    def trim(d, defaults):
        return {k: v for k, v in d.items() if k not in defaults or v != defaults[k]}

    def container(c):
        image = str(c.get("image", "")).rpartition("/")[2]
        latest = "@" not in image and image.partition(":")[2] in ("", "latest")
        c = trim(c, CONTAINER_DEFAULTS | {"imagePullPolicy": "Always" if latest else "IfNotPresent"})
        if c.get("ports"):
            c["ports"] = [trim(p, {"protocol": "TCP"}) for p in c["ports"]]
        return c

    pod = trim(template.get("spec") or {}, POD_DEFAULTS)
    for field in ("containers", "initContainers"):
        if pod.get(field):
            pod[field] = [container(c) for c in pod[field]]
    return {**template, "spec": pod}


def containers(pod):
    return (pod.get("containers") or []) + (pod.get("initContainers") or [])


def port_names(obj):
    return {p.get("name") for c in containers(obj.pod) for p in c.get("ports") or []}


def port_numbers(obj):
    return {p.get("containerPort") for c in containers(obj.pod) for p in c.get("ports") or []}


def references(pod):
    """(kind, name, key, frozen) of what the pod needs to start. frozen: a running pod never sees a new value."""
    for c in containers(pod):
        for e in c.get("envFrom") or []:
            for field, kind in (("configMapRef", "ConfigMap"), ("secretRef", "Secret")):
                ref = e.get(field)
                if ref and not ref.get("optional"):
                    yield kind, ref.get("name"), None, True
        for e in c.get("env") or []:
            for field, kind in (("configMapKeyRef", "ConfigMap"), ("secretKeyRef", "Secret")):
                ref = (e.get("valueFrom") or {}).get(field)
                if ref and not ref.get("optional"):
                    yield kind, ref.get("name"), ref.get("key"), True
    frozen = {m.get("name") for c in containers(pod) for m in c.get("volumeMounts") or [] if m.get("subPath")}
    for v in pod.get("volumes") or []:
        sources = [v] + ((v.get("projected") or {}).get("sources") or [])
        for s in sources:
            for field, kind, name in (("configMap", "ConfigMap", "name"), ("secret", "Secret", "secretName")):
                ref = s.get(field)
                if ref and not ref.get("optional"):
                    for item in ref.get("items") or [{}]:
                        yield kind, ref.get(name) or ref.get("name"), item.get("key"), v.get("name") in frozen
        if v.get("persistentVolumeClaim"):
            yield "PersistentVolumeClaim", v["persistentVolumeClaim"].get("claimName"), None, False
    if pod.get("serviceAccountName"):
        yield "ServiceAccount", pod["serviceAccountName"], None, False


# ---------------------------------------------------------------- what the API server refuses


def pick(spec, *names, **defaults):
    return {n: spec.get(n) for n in names} | {n: spec.get(n, d) for n, d in defaults.items()}


def claim(doc, template=False):
    """A volume claim as the API server compares it."""
    spec = dict(doc.get("spec") or {})
    spec.setdefault("volumeMode", "Filesystem")
    resources = spec.pop("resources", None) or {}
    if template:
        meta = {k: v for k, v in (doc.get("metadata") or {}).items() if k != "creationTimestamp" and v}
        sizes = {k: {n: quantity(q) for n, q in (v or {}).items()} for k, v in resources.items() if v}
        return {"metadata": meta, "spec": spec, "resources": sizes}
    spec.pop("volumeAttributesClassName", None)
    return spec


def frozen_fields(o, suspended=False):
    """The part of an object that can not change once it exists."""
    s, doc, kind = o.spec, o.doc, o.kind
    if kind in ("Deployment", "DaemonSet", "ReplicaSet") and o.group == "apps":
        return pick(s, "selector")
    if kind == "StatefulSet":
        free = ("replicas", "ordinals", "template", "updateStrategy", "revisionHistoryLimit", "minReadySeconds",
                "persistentVolumeClaimRetentionPolicy", "volumeClaimTemplates")
        return {**{k: v for k, v in s.items() if k not in free}, **pick(s, podManagementPolicy="OrderedReady", serviceName=""),
                "volumeClaimTemplates": [claim(c, True) | {"name": (c.get("metadata") or {}).get("name")} for c in s.get("volumeClaimTemplates") or []]}
    if kind == "Job":
        fields = pick(s, "selector", "podFailurePolicy", "backoffLimitPerIndex", completionMode="NonIndexed") | {"template": settled(o.template)}
        if suspended:  # where the pods run can still change
            pod = {k: v for k, v in fields["template"]["spec"].items() if k not in ("nodeSelector", "affinity", "tolerations", "schedulingGates")}
            fields["template"] = {"spec": pod}
        return fields | ({} if s.get("completionMode") == "Indexed" else pick(s, "completions"))
    if kind == "PersistentVolumeClaim":
        return claim(doc)
    if kind == "PersistentVolume":
        free = ("capacity", "accessModes", "persistentVolumeReclaimPolicy", "claimRef", "storageClassName", "mountOptions",
                "nodeAffinity", "volumeAttributesClassName")
        return {k: v for k, v in s.items() if k not in free} | pick(s, volumeMode="Filesystem")
    if kind in ("RoleBinding", "ClusterRoleBinding"):
        ref = doc.get("roleRef") or {}
        return {"roleRef": {**ref, "apiGroup": ref.get("apiGroup") or "rbac.authorization.k8s.io"}}
    if kind == "StorageClass":
        return pick(doc, "provisioner", "parameters", reclaimPolicy="Delete", volumeBindingMode="Immediate")
    if kind == "PriorityClass":
        return pick(doc, value=0, preemptionPolicy="PreemptLowerPriority")
    if kind == "CustomResourceDefinition":
        return {"scope": s.get("scope"), "names": pick(s.get("names") or {}, "kind", "plural")}
    if kind == "IngressClass":
        return pick(s, "controller")
    if kind == "Secret":
        return pick(doc, type="Opaque")
    return {}


def rejected(old, new):
    """Reasons why the API server refuses to update old to new."""
    o, n = old.spec, new.spec
    suspended = old.kind == "Job" and bool(o.get("suspend"))
    fields = changes(frozen_fields(old, suspended), frozen_fields(new, suspended))
    if old.kind == "PersistentVolumeClaim":
        # The cluster fills these in, maybe with the same value
        fields = [f for f in fields if f not in ("storageClassName", "volumeName") or o.get(f) is not None]
        a, b = (quantity(((s.get("resources") or {}).get("requests") or {}).get("storage", 0)) for s in (o, n))
        if isinstance(a, float) and isinstance(b, float) and b < a:
            yield "a volume can not shrink"
    if old.kind == "Service" and n.get("type") != "ExternalName" and o.get("type") != "ExternalName":
        a, b = o.get("clusterIP") or "", n.get("clusterIP") or ""
        if b and a != b:
            yield f"clusterIP can not change to {b}"
        elif a == "None" and n.get("type") in ("NodePort", "LoadBalancer"):
            yield f"a headless Service can not become a {n['type']}"
    if old.kind == "StatefulSet":
        a, b = o.get("updateStrategy") or {}, n.get("updateStrategy") or {}
        if b.get("type") == "OnDelete" and a.get("type", "RollingUpdate") != "OnDelete" and "rollingUpdate" not in b:
            yield "updateStrategy keeps the old rollingUpdate settings, which OnDelete does not allow. Set rollingUpdate: null"
    if old.kind == "Job" and o.get("completionMode") == "Indexed" and o.get("completions") != n.get("completions") != n.get("parallelism", 1):
        yield "completions of an indexed Job can only change together with parallelism"
    if old.kind == "CustomResourceDefinition":
        stored = {v.get("name") for v in o.get("versions") or [] if v.get("storage")}
        gone = stored - {v.get("name") for v in n.get("versions") or []}
        if gone:
            yield f"version {', '.join(sorted(gone))} is removed, but objects are stored in it"
    if old.kind in ("ConfigMap", "Secret") and old.doc.get("immutable") and (old.data != new.data or not new.doc.get("immutable")):
        yield "it is marked immutable"
    if fields:
        yield f"{', '.join(fields)} can not change"


# ---------------------------------------------------------------- the checks


class Check:
    def __init__(self, old, new):
        self.old, self.new, self.findings = old, new, []
        self.old_pods = [o for o in old.values() if o.template and not o.hook]
        self.new_pods = [o for o in new.values() if o.template and not o.hook]
        self.pairs = [(old[k], o) for k, o in new.items() if k in old and not o.hook and not old[k].hook]
        self.gone = [o for k, o in old.items() if k not in new and not o.hook]
        self.refused = set()

    def add(self, level, code, obj, message, fix=""):
        self.findings.append({"level": level, "code": code, "object": str(obj), "namespace": obj.ns, "message": message, "fix": fix})

    def run(self):
        for check in (self.refusals, self.data_loss, self.missing, self.traffic, self.routes, self.selectors, self.rollouts, self.config, self.restarts):
            check()
        self.findings.sort(key=lambda f: LEVELS.index(f["level"]))
        return self.findings

    def find(self, objects, kind, ns, name):
        return next((o for (g, k, n, m), o in objects.items() if (k, n, m) == (kind, ns, name)), None)

    def replicas(self, obj):
        objects = self.old if self.old.get(obj.key) is obj else self.new
        for h in objects.values():
            target = h.spec.get("scaleTargetRef") or {}
            if h.kind == "HorizontalPodAutoscaler" and h.ns == obj.ns and (target.get("kind"), target.get("name")) == (obj.kind, obj.name):
                return h.spec.get("minReplicas") or 1
        count = obj.spec.get("replicas")
        return 1 if count is None else count

    def refusals(self):
        for old, new in self.pairs:
            for reason in rejected(old, new):
                self.refused.add(new.key)
                fix = {"StatefulSet": "Delete it with --cascade=orphan first, the pods and volumes stay.",
                       "Job": "Give the Job a new name, or make it a hook.",
                       "PersistentVolumeClaim": "Create a new claim and copy the data.",
                       "Service": "Create a second Service, or delete this one first."}.get(new.kind, "Give it a new name, or delete it first.")
                self.add("error", "rejected", new, f"the upgrade fails: {reason}", fix)
        for o in self.new_pods:
            if o.kind in ROLLING and o.spec.get("selector") and not matches(o.spec["selector"], o.labels):
                self.add("error", "rejected", o, "the upgrade fails: the selector does not match the labels of its own pods")

    def data_loss(self):
        for o in self.gone:
            if o.kept:
                continue
            fix = "Add the annotation helm.sh/resource-policy: keep (or Prune=false for Argo CD) in an earlier release to keep it."
            if o.kind == "PersistentVolumeClaim":
                self.add("error", "data-loss", o, "the claim is removed, and its volume with it unless the reclaim policy is Retain", fix)
            elif o.kind == "Namespace":
                self.add("error", "data-loss", o, "the namespace is removed with everything in it", fix)
            elif o.kind == "CustomResourceDefinition":
                name = (o.spec.get("names") or {}).get("kind", "custom")
                self.add("error", "data-loss", o, f"every {name} object in the cluster is removed with it", fix)
            elif o.kind == "StatefulSet" and o.spec.get("volumeClaimTemplates"):
                if (o.spec.get("persistentVolumeClaimRetentionPolicy") or {}).get("whenDeleted") == "Delete":
                    self.add("error", "data-loss", o, "it is removed, and its volumes too (whenDeleted: Delete)")
                else:
                    self.add("warning", "data-loss", o, "it is removed. Its volumes stay, but a StatefulSet with another name starts empty")
        for old, new in self.pairs:
            policy = (new.spec.get("persistentVolumeClaimRetentionPolicy") or {}).get("whenScaled")
            if new.kind == "StatefulSet" and policy == "Delete" and self.replicas(new) < self.replicas(old):
                self.add("error", "data-loss", new, f"scaling from {self.replicas(old)} to {self.replicas(new)} removes volumes (whenScaled: Delete)")

    def missing(self):
        """Pods that can not start, because the upgrade removes what they need."""
        for o in self.new_pods:
            seen = set()
            for kind, name, key, _ in references(o.pod):
                before, after = self.find(self.old, kind, o.ns, name), self.find(self.new, kind, o.ns, name)
                if not before or before.hook or (kind, name, key) in seen:
                    continue
                seen.add((kind, name, key))
                if not after and not before.kept:
                    self.add("error", "missing", o, f"new pods can not start: {kind}/{name} is removed, but still used")
                elif after and key and key in before.data and key not in after.data:
                    self.add("error", "missing", o, f"new pods can not start: key {key} is removed from {kind}/{name}, but still used")

    def behind(self, service, pods):
        selector = service.spec.get("selector")
        return [p for p in pods if selector and p.kind != "Job" and p.ns == service.ns and matches(selector, p.labels)]

    def traffic(self):
        for old, new in self.pairs:
            if new.kind != "Service" or new.spec.get("type") == "ExternalName":
                continue
            before, after = self.behind(old, self.old_pods), self.behind(new, self.new_pods)
            if not before or not new.spec.get("selector"):
                continue
            if not after:
                self.add("error", "no-traffic", new, f"it matches no pods any more. Before, it matched {', '.join(map(str, before))}")
                continue
            # Pods of the old version that keep running until the new ones are ready
            running = [o for o in self.behind(new, self.old_pods) if o.key in self.new]
            if not running:
                renamed = all(o.key not in self.new for o in before)
                why = (f"{', '.join(map(str, before))} is replaced by {', '.join(map(str, after))}, and removed without waiting for it" if renamed
                       else "the running pods do not match the new selector, and the Service changes at once")
                fix = ("Add the new workload in one release and remove the old one in the next." if renamed
                       else "Add the new label to the pods in one release, and use it in the Service in the next.")
                when = "after the old pods stop, nothing answers" if renamed else "nothing answers"
                self.add("error", "traffic-gap", new, f"{when} until the first new pod is ready: {why}", fix)
                continue
            was = {p.get("port"): p.get("targetPort", p.get("port")) for p in old.spec.get("ports") or []}
            for p in new.spec.get("ports") or []:
                target, number = p.get("targetPort", p.get("port")), p.get("port")
                if isinstance(target, str) and not target.isdigit():
                    if not any(target in port_names(o) for o in after):
                        if any(was.get(number) in port_names(o) for o in before) or number in was and not isinstance(was[number], str):
                            self.add("error", "no-traffic", new, f"port {number} goes to the container port {target}, which no pod has")
                    elif number in was and not any(target in port_names(o) for o in running):
                        self.add("error", "traffic-gap", new, f"port {number} goes to the container port {target}, which the running pods do not have. It gets no traffic until the first new pod is ready",
                                 "Add the named port to the pods in one release, and use it in the Service in the next.")
                elif number in was and was[number] != target and any(int(target) in port_numbers(o) for o in after) \
                        and any(port_numbers(o) for o in running) and not any(int(target) in port_numbers(o) for o in running):
                    self.add("warning", "traffic-gap", new, f"port {number} now goes to {target}, but the running pods listen on {was[number]}. Requests to them fail during the rollout",
                             "Name the container port in one release, use the name as targetPort in the next, and then change the number.")

    def routes(self):
        """Ingress and Gateway API backends."""
        def backends(o):
            if o.kind == "Ingress":
                spots = [p.get("backend") or {} for r in o.spec.get("rules") or [] for p in (r.get("http") or {}).get("paths") or []]
                for b in spots + [o.spec.get("defaultBackend") or {}]:
                    s = b.get("service") or {}
                    if s:
                        yield s.get("name"), (s.get("port") or {}).get("number") or (s.get("port") or {}).get("name")
            elif o.kind in ("HTTPRoute", "GRPCRoute", "TCPRoute", "TLSRoute"):
                for r in o.spec.get("rules") or []:
                    for b in r.get("backendRefs") or []:
                        if b.get("kind", "Service") == "Service" and b.get("namespace", o.ns) == o.ns:
                            yield b.get("name"), b.get("port")

        for o in self.new.values():
            for name, port in dict.fromkeys(backends(o)):
                before, after = self.find(self.old, "Service", o.ns, name), self.find(self.new, "Service", o.ns, name)
                if not before:
                    continue
                if not after:
                    if not before.kept:
                        self.add("error", "no-traffic", o, f"it sends traffic to Service/{name}, which is removed")
                    continue
                has = lambda s: any(port in (p.get("port"), p.get("name")) for p in s.spec.get("ports") or [])  # noqa: E731
                if port and not has(after) and has(before):
                    self.add("error", "no-traffic", o, f"it sends traffic to port {port} of Service/{name}, which is removed")

    def selectors(self):
        """Policies that silently stop covering pods."""
        effect = {"PodDisruptionBudget": ("selector", "a node drain can stop all pods at once"),
                  "NetworkPolicy": ("podSelector", "its rules do not apply any more")}
        for old, new in self.pairs:
            if new.kind not in effect:
                continue
            field, result = effect[new.kind]
            count = lambda o, pods: [p for p in pods if p.ns == o.ns and matches(o.spec.get(field) or {}, p.labels)]  # noqa: E731
            before = count(old, self.old_pods)
            if before and not count(new, self.new_pods):
                self.add("warning", "uncovered", new, f"it matches no pods any more, so {result}. Before, it matched {', '.join(map(str, before))}")
        for new in self.new.values():
            if new.kind != "PodDisruptionBudget":
                continue
            blocked = self.blocks(new, self.new_pods)
            old = self.old.get(new.key)
            if blocked and not (old and self.blocks(old, self.old_pods)):
                self.add("warning", "drain-blocked", new, f"it never allows a pod of {blocked} to stop, so node drains and cluster upgrades hang")

    def blocks(self, pdb, pods):
        low, high = pdb.spec.get("minAvailable"), pdb.spec.get("maxUnavailable")
        for p in pods:
            if p.kind in ("Deployment", "StatefulSet", "Rollout") and p.ns == pdb.ns and matches(pdb.spec.get("selector") or {}, p.labels):
                count = self.replicas(p)
                if count and (str(high) in ("0", "0%") or low is not None and share(low, count, math.ceil) >= count):
                    return p
        return None

    def rollouts(self):
        for old, new in self.pairs:
            if new.key in self.refused or new.kind not in ("Deployment", "Rollout") or not changes(settled(old.template), settled(new.template)):
                continue
            count = self.replicas(new)
            strategy = new.spec.get("strategy") or {}
            level = "info" if strategy == old.spec.get("strategy") else "warning"  # no news if it was like this before
            if not count or not self.replicas(old):
                continue
            if strategy.get("type") == "Recreate":
                self.add(level, "downtime", new, "all pods stop before new ones start (strategy: Recreate)")
                continue
            rolling = strategy.get("rollingUpdate") or {}
            if share(rolling.get("maxUnavailable", "25%"), count, math.floor) >= count:
                self.add(level, "downtime", new, f"all {count} pods may stop at the same time (maxUnavailable: {rolling['maxUnavailable']})")
            for kind, name, _, _ in references(new.pod):
                pvc = kind == "PersistentVolumeClaim" and self.find(self.new, kind, new.ns, name)
                modes = set(pvc.spec.get("accessModes") or []) if pvc else set()
                if modes and modes <= {"ReadWriteOnce", "ReadWriteOncePod"} and share(rolling.get("maxSurge", "25%"), count, math.ceil):
                    self.add("warning", "stuck-rollout", new, f"{pvc} can only be used on one node, so a new pod on another node waits forever for the old one",
                             "Use strategy: Recreate, or a StatefulSet.")

    def config(self):
        changed = {(n.kind, n.ns, n.name): {k for k in {**o.data, **n.data} if o.data.get(k) != n.data.get(k)}
                   for o, n in self.pairs if n.kind in ("ConfigMap", "Secret")}
        for old, new in self.pairs:
            if new.kind not in ROLLING or changes(settled(old.template), settled(new.template)):
                continue
            notes = {**new.annotations, **((new.template.get("metadata") or {}).get("annotations") or {})}
            if any("reloader.stakater.com" in k for k in notes):
                continue
            stale = {}
            for kind, name, key, frozen in references(new.pod):
                keys = changed.get((kind, new.ns, name), set())
                if frozen and (key in keys if key else keys):
                    stale[f"{kind}/{name}"] = True
            for source in stale:
                self.add("warning", "stale-config", new, f"{source} changes, but the pods do not restart and keep the old values",
                         "Add a hash of it to the pod annotations.")
        for new in self.new.values():
            if new.kind not in ("Deployment", "StatefulSet", "Rollout") or new.spec.get("replicas") is None:
                continue
            scaler = lambda objects: any(h.kind == "HorizontalPodAutoscaler" and h.ns == new.ns and (h.spec.get("scaleTargetRef") or {}).get("name") == new.name  # noqa: E731
                                         and (h.spec.get("scaleTargetRef") or {}).get("kind") == new.kind for h in objects.values())
            old = self.old.get(new.key)
            if scaler(self.new) and not (old and old.spec.get("replicas") is not None and scaler(self.old)):
                self.add("warning", "scale-reset", new, f"every deploy sets it back to {new.spec['replicas']} replicas, whatever the autoscaler chose", "Remove replicas.")

    def restarts(self):
        for old, new in self.pairs:
            paths = changes(settled(old.template), settled(new.template)) if new.kind in ROLLING and new.key not in self.refused else []
            if paths:
                only = " (labels and annotations only)" if all(p.startswith("metadata.") for p in paths) else ""
                more = f" and {len(paths) - 3} more" if len(paths) > 3 else ""
                self.add("info", "restart", new, f"pods restart{only}: {', '.join(paths[:3])}{more}")


def share(value, total, rounding):
    """A number of pods, given as a number or a percentage."""
    text = str(value)
    return rounding(total * float(text[:-1]) / 100) if text.endswith("%") else int(value)


def compare(old, new):
    return Check(old, new).run()


# ---------------------------------------------------------------- rendering


def run(*command, cwd=None):
    if not shutil.which(command[0]):
        raise Failure(f"{command[0]} is needed for this, and not installed")
    done = subprocess.run(command, cwd=cwd, capture_output=True)
    if done.returncode:
        raise Failure(f"{' '.join(map(str, command[:3]))} failed: {done.stderr.decode(errors='replace').strip()}")
    return done.stdout


def render(path, args):
    """Manifests of a chart, a kustomization, a directory or a file."""
    path = Path(path)
    if (path / "Chart.yaml").is_file():
        chart = yaml.load((path / "Chart.yaml").read_text(), Loader)
        if chart.get("dependencies") and not (path / "charts").is_dir():
            run("helm", "dependency", "build", str(path))
        flags = [f for v in args.values for f in ("--values", str(path / v))] + [f for s in args.set for f in ("--set", s)]
        return run("helm", "template", args.release, str(path), "--namespace", args.namespace, "--is-upgrade", *flags).decode()
    if any((path / n).is_file() for n in ("kustomization.yaml", "kustomization.yml", "Kustomization")):
        return run("kubectl", "kustomize", str(path)).decode()
    if path.is_dir():
        files = sorted(f for f in path.rglob("*") if f.suffix in (".yaml", ".yml"))
        return "\n---\n".join(f.read_text() for f in files)
    return path.read_text()


def at_revision(path, ref):
    """A copy of the directory's repository at the commit where this branch left ref."""
    path = Path(path).resolve()
    where = path if path.is_dir() else path.parent
    top = Path(run("git", "rev-parse", "--show-toplevel", cwd=where).decode().strip())
    base = run("git", "merge-base", ref, "HEAD", cwd=top).decode().strip()
    copy = Path(tempfile.mkdtemp(prefix="manifestproof-"))
    archive = copy / "archive.tar"
    archive.write_bytes(run("git", "archive", base, cwd=top))
    shutil.unpack_archive(archive, copy / "tree", "tar", **({"filter": "data"} if sys.version_info >= (3, 12) else {}))
    return copy, copy / "tree" / path.relative_to(top)


# ---------------------------------------------------------------- command line


def allowed(finding, rules):
    return any(finding["code"] == code and target in ("", finding["object"]) for code, _, target in (r.partition(":") for r in rules))


def show(findings, style):
    errors, warnings = (sum(f["level"] == level for f in findings) for level in LEVELS[:2])
    if style == "json":
        return json.dumps(findings, indent=2)
    total = f"{errors} error{'s' * (errors != 1)}, {warnings} warning{'s' * (warnings != 1)}"
    if style == "markdown":
        lines = [f"### manifestproof: {total}", ""]
        serious = [f for f in findings if f["level"] != "info"]
        if serious:
            cell = lambda t: t.replace("|", "\\|").replace("\n", " ")  # noqa: E731
            lines += ["| | Object | What happens |", "|---|---|---|"]
            lines += [f"| {f['level']} `{f['code']}` | `{f['object']}` | {cell(f['message'])}. {cell(f['fix'])} |" for f in serious]
        info = [f for f in findings if f["level"] == "info"]
        if info:
            lines += ["", f"<details><summary>For information: {len(info)}</summary>", ""] + [f"- `{f['object']}`: {f['message']}" for f in info] + ["", "</details>"]
        return "\n".join(lines)
    lines = []
    for f in findings:
        lines.append(f"{f['level'].upper()} [{f['code']}] {f['object']}\n  {f['message']}" + (f"\n  {f['fix']}" if f["fix"] else "") + "\n")
    return "\n".join(lines + [total])


def main(argv=None):
    parser = argparse.ArgumentParser(prog="manifestproof", description="Tells what a Kubernetes upgrade will do, before you run it.")
    commands = parser.add_subparsers(dest="command", required=True)
    diff = commands.add_parser("diff", help="compare two sets of rendered manifests")
    diff.add_argument("old", help="file, directory, chart or kustomization, or - for stdin")
    diff.add_argument("new")
    check = commands.add_parser("check", help="compare the working tree with a git revision")
    check.add_argument("paths", nargs="+", help="charts, kustomizations or directories with manifests")
    check.add_argument("--against", default="origin/main", metavar="REF", help="default: origin/main")
    for p in (diff, check):
        p.add_argument("--values", action="append", default=[], metavar="FILE", help="helm values file, relative to the chart")
        p.add_argument("--set", action="append", default=[], metavar="KEY=VALUE", help="helm value")
        p.add_argument("--release", default="release", help="helm release name")
        p.add_argument("--namespace", default="default")
        p.add_argument("--allow", action="append", default=[], metavar="CODE[:Kind/name]", help="accept a finding")
        p.add_argument("--format", choices=("text", "markdown", "json"), default="text")
    args = parser.parse_args(argv)
    copies = []
    try:
        if args.command == "diff":
            read = lambda p: sys.stdin.read() if p == "-" else render(p, args)  # noqa: E731
            pairs = [(read(args.old), read(args.new))]
        else:
            pairs = []
            for path in args.paths:
                copy, before = at_revision(path, args.against)
                copies.append(copy)
                pairs.append((render(before, args) if before.exists() else "", render(path, args)))
        old, new = ({k: o for text in side for k, o in parse(text, args.namespace, name).items()} for side, name in zip(zip(*pairs), ("the old version", "the new version")))
        if not old and not new:
            raise Failure("no Kubernetes objects found")
    except (Failure, OSError) as e:
        print(f"manifestproof: {e}", file=sys.stderr)
        return 2
    finally:
        for copy in copies:
            shutil.rmtree(copy, ignore_errors=True)
    findings = [f for f in compare(old, new) if not allowed(f, args.allow)]
    print(show(findings, args.format))
    return int(any(f["level"] == "error" for f in findings))


if __name__ == "__main__":
    sys.exit(main())
