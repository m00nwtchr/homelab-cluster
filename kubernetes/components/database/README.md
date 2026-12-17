# Database component (kro)

The default component provisions a PostgresDatabase and authorizes certificate
mounts through Kubernetes admission on the existing application ServiceAccount.
Use `database/admission/manual` for charts needing explicit Pod labels;
`database/manual` provisions only the database.

Refer to [the PostgreSQL admission cutover guide](../../../docs/postgres-admission.md)
for substitutions, per-container and external-account configuration, and rollout
checks. Existing database/owner reclaim policies, URL Secret names and TLS paths
are preserved.

The previous migration from nested Flux-managed database resources to KRO may
still require a separate inventory/ownership handoff. Do not remove historical
prune protections from retained resources or delete an old nested Kustomization
until you have verified its inventory and the database/role identity. The
connection Secret itself has no prune-disable annotation in the current RGD.

<!-- Historical migration notes from the previous Flux-to-KRO conversion; not current admission rollout steps.
## Existing cluster migration (mandatory two-phase rollout)

Do **not** deploy this cutover on an unprepared cluster. Flux's old nested
Kustomization inventory and app Secret inventory would otherwise be eligible
for garbage collection. In particular, CNPG DatabaseRole reclaim policy is
`delete`.

1. Merge and reconcile the preparation PR separately. It installs the RGD
   through `kro-system/kro-database` (which depends on kro and CNPG), adds
   `kustomize.toolkit.fluxcd.io/prune: disabled` to the old Secret, Database
   and DatabaseRole manifests, and sets the old nested Kustomization's
   `deletionPolicy: Orphan`. Do not proceed merely because Git is updated:
   the protections must be present on live objects.
2. Check the API and legacy Kustomizations:

   ```sh
   flux reconcile kustomization kro-database -n kro-system --with-source
   kubectl wait --for=condition=Ready rgd/postgresdatabase --timeout=300s
   kubectl wait --for=condition=Established crd/postgresdatabases.kro.run --timeout=120s
   kubectl get kustomizations -A -o json | jq -r '
     .items[] | select(.spec.path == "./kubernetes/components/database/base/postgres") |
     [.metadata.namespace,.metadata.name,.spec.deletionPolicy] | @tsv'
   ```

   Every listed legacy Kustomization must report `Orphan`. Reconcile
   application Kustomizations and then their nested DB Kustomizations if
   necessary; inspect Ready and the applied Git revision. For each
   application, check the following live objects (replace APP, OWNER and NS):

   ```sh
   kubectl -n postgres get database "postgres-$APP" -o json
   kubectl -n postgres get databaserole "postgres-$OWNER" -o json
   kubectl -n "$NS" get secret "$APP-postgres" -o json |
     jq '{metadata: {uid: .metadata.uid, annotations: .metadata.annotations}}'
   ```

   All three must have the prune-disabled annotation. Record their UIDs and
   the existing connection Secret's decoded URL (or a hash); verify current
   database/role specs and take a backup. Check for duplicate database/owner
   names across applications, and resolve any conflicting controllers before
   proceeding. Do not remove protection annotations or delete any live child.
3. Only after these checks, merge the cutover PR. The application
   Kustomizations now apply the PostgresDatabase instance. The legacy nested
   Kustomization is pruned but orphans its children, and the connection Secret
   is skipped by Flux pruning. kro should adopt all three existing resources
   in place. The old base files are deliberately retained for any legacy
   Kustomization still reconciling the old path during the rollout.
4. Verify each instance reaches Ready and all three existing child UIDs and
   the Secret URL are unchanged:

   ```sh
   kubectl get postgresdatabases -A
   kubectl -n "$NS" wait --for=condition=Ready "postgresdatabase/$APP" --timeout=300s
   kubectl -n postgres get database "postgres-$APP"
   kubectl -n postgres get databaserole "postgres-$OWNER"
   kubectl -n "$NS" get secret "$APP-postgres"
   ```

   Check kro events, CNPG applied status, application connectivity and that
   kro's ApplySet labels appear on the existing children. Confirm the old
   Kustomizations no longer exist. Compare the UIDs and URL to the recorded
   values, not just resource names. If adoption or RGD validation fails, stop
   the rollout and investigate; do not delete/recreate the instance to retry.

## Testing

Render a minimal consumer locally with kustomize (using the same
`--load-restrictor LoadRestrictionsNone` as Flux) and `flux envsubst --strict`.
Check APP alone, DATABASE_OWNER=hass with APP=home-assistant, the single
extension list, and Immich's multiline extension list. Confirm both component
paths render a PostgresDatabase and only the default path patches HelmRelease.
On a disposable cluster with the installed CNPG CRDs and kro 0.9.4, apply
the RGD and wait for its Ready condition before testing instance admission.
The live migration must still be verified as described above.

## Lifecycle and rollback

Prune-disabled annotations on children protect against **Flux** garbage
collection only; they do not prevent kro from deleting children when an
instance is deleted. This preserves the original CNPG role reclaim policy and
database reclaim default. Do not delete an instance to undo a migration, or
remove the RGD/CRD while instances exist. A rollback is an explicit ownership
handoff, not a blind Git revert. Suspend the affected reconciliation and
plan/test the handoff with the installed kro version before removing any
instance. After all apps migrate, the unused legacy base files can be
removed separately.

-->
