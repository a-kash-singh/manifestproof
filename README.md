# manifestproof

Tells what a Kubernetes upgrade will do, before you merge it.

A diff shows which lines change. It does not tell you that the API server will refuse the change, that Helm
will delete a volume, or that a Service has no pods for a minute. manifestproof compares the old and the new
manifests and says that. It needs no cluster and no credentials.

[See six examples with real output](https://a-kash-singh.github.io/manifestproof/)

```
$ manifestproof diff old.yaml new.yaml

ERROR [rejected] StatefulSet/db
  the upgrade fails: volumeClaimTemplates[data].resources.requests.storage can not change
  Delete it with --cascade=orphan first, the pods and volumes stay.

ERROR [traffic-gap] Service/api
  nothing answers until the first new pod is ready: the running pods do not match the new selector, and the Service changes at once
  Add the new label to the pods in one release, and use it in the Service in the next.

WARNING [stale-config] Deployment/worker
  ConfigMap/worker changes, but the pods do not restart and keep the old values
  Add a hash of it to the pod annotations.

INFO [restart] Deployment/api
  pods restart (labels and annotations only): metadata.labels.tier

2 errors, 1 warning
```

The exit code is 1 when there is an error, so it can gate a pull request.

## Use

```
pipx install manifestproof

manifestproof check PATH...                 # the working tree against the point where the branch left origin/main
manifestproof check PATH --against v1.2.0   # or any other git revision
manifestproof diff old.yaml new.yaml        # two rendered files, directories, charts or kustomizations
helm get manifest shop | manifestproof diff - charts/shop --release shop    # what is installed against the chart
```

A path is a Helm chart (needs `helm`), a kustomization (needs `kubectl`), or a directory with manifests.
`--values`, `--set`, `--release` and `--namespace` are passed to Helm. `--format markdown` and `--format json`
are for comments and other tools. Accept a finding on purpose with `--allow downtime:Deployment/worker`.

## What it finds

| Code | Meaning |
|---|---|
| `rejected` | the API server refuses the change: selectors, volume claims, Jobs, role bindings, immutable config, ... |
| `data-loss` | a volume claim, namespace or CRD leaves the manifests and is deleted with its contents |
| `missing` | new pods can not start, because a ConfigMap, Secret, key or claim they use is removed |
| `no-traffic` | a Service, Ingress or HTTPRoute points to something that is gone |
| `traffic-gap` | the change works in the end, but requests fail during the rollout |
| `downtime` | all pods stop before new ones start |
| `stuck-rollout` | the new pod may wait forever for a volume the old one holds |
| `stale-config` | the config changes, but running pods never see it |
| `scale-reset` | every deploy undoes what the autoscaler chose |
| `drain-blocked`, `uncovered` | a PodDisruptionBudget blocks node drains, or a policy covers no pods any more |
| `restart` | for information: which pods restart, and why |

Only what the change causes is reported, not old problems. It is not a linter.

## On every pull request

```yaml
on:
  pull_request:
    paths: ["charts/**"]
permissions:
  contents: read
  pull-requests: write
jobs:
  manifestproof:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v7
      - uses: a-kash-singh/manifestproof@v1
        with:
          paths: charts/shop
          args: --values prod.yaml
```

## How it is tested

- `test_server.py` makes 148 changes on a real API server and compares its answer with the `rejected` rules.
- 197 upgrades from the history of 14 public charts were compared as well. 801 of the 812 changed objects could be
  tried on a current API server, and all 801 got the same answer from both.
- The traffic findings were checked with live rollouts while a client sent requests.

One finding from those charts: in 2020 the argo-events chart marked its CRDs with the hook
`crd-install`, which Helm 3 ignores. That removes them from the release, so Helm deletes them on upgrade, together
with every object of these types. The diff only shows a new annotation.

[BACKTEST.md](BACKTEST.md) shows it on 15 upgrades that failed for real users: it names the object in 13 of them.

## Limits

- The rules match Kubernetes 1.33 and later. Older versions refuse a little more.
- It sees manifests, not the cluster. Changes made by hand, admission policies and quotas are unknown to it.
- Whether requests really fail also depends on how the app starts and stops.
- Custom resources are only checked for removal of their CRD.
- Objects that Helm hooks create are skipped.

MIT license.
