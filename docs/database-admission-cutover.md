# Database certificate admission cutover

The final state has one token-request CSI driver, two restricted workload
ClusterIssuers, and namespaced infrastructure Issuers. Do not merge this PR
onto an actively reconciling production cluster as a one-step migration.

## 1. Prepare without granting new workload identities

- Back up PostgreSQL and Dragonfly; record the existing PostgresDatabase
  instances, their UIDs, CNPG DatabaseRole/Database objects and connection
  Secrets, and the currently issued certificates' expiration times.
- Suspend the existing database-consuming Flux Kustomizations and the
  cert-manager CSI driver Kustomization. Do not suspend the running workloads
  or delete their mounted certificates. Schedule a maintenance window.
- Install cert-manager-approver-policy from this branch against the existing
  cert-manager CRDs (the manifests in
  `kubernetes/apps/cert-manager/cert-manager/approver-policy`).
  Wait for its HelmRelease and CertificateRequestPolicy CRD to be Ready.
  Do not grant the new app ServiceAccounts CertificateRequest creation while
  the default approver still approves the workload signers.
- Prepare the namespaced infrastructure issuers and CA reflection, preserving
  the existing CA key material. Apply the issuer and Certificate changes in
  `postgres/cnpg/cluster` and the Dragonfly infrastructure issuer/RBAC changes
  in `database/dragonfly/app`. Verify they are Ready and that the namespaced
  infrastructure certificates issue and renew. Do not roll out migrated app
  Pods yet.

## 2. Transfer the existing database instances without pruning

Every previously component-created PostgresDatabase is now applied by
`<workload-kustomization>-database-auth`, rather than the workload
Kustomization. Before advancing the source revision, temporarily mark each
existing instance with `kustomize.toolkit.fluxcd.io/prune: disabled` using
`kubectl annotate postgresdatabase -n <namespace> <name>
kustomize.toolkit.fluxcd.io/prune=disabled --overwrite` (one command per
instance). This is a migration-only annotation, not a connection Secret
annotation. Keep the original workload Kustomizations suspended during
adoption. Verify that every original instance still has its original UID
and that the new authorization Kustomization owns it before resuming the
workload Kustomization. Remove the temporary annotation after checking the
old inventory no longer owns/tracks the instance. Never delete and recreate
an existing instance to transfer ownership.

## 3. Restrict signing, then provision workload authorization

- Advance Flux to the new revision while the affected workloads and CSI
  driver remain suspended. Reconcile cert-manager and confirm its default
  approver no longer has approval permissions for either workload signer.
  Confirm the namespaced issuers still work.
- Reconcile `kro-registry` and wait for the bootstrapped registry ConfigMap
  in kro-system. Then reconcile `kro-config`. Check the RGD Ready conditions,
  all admission policy CEL typechecking warnings, and that the shared issuer
  guard is installed.
- Reconcile the new `*-database-auth` Kustomizations. Wait for the instance
  Ready conditions, generated admission bindings, exact approval policies
  and RBAC, and each required registry entry. The registry is assembled
  asynchronously by the existing Flux Operator; absence of an entry prevents
  protected Pod creation, rather than permitting it.

The CSR guard is cluster-wide: direct requests for non-workload issuers are
limited to the cert-manager controller and DFGuard's two local infrastructure
issuers. Other controllers that create CertificateRequests directly must be
explicitly reviewed and allowlisted before installation. Standard Certificate
objects continue to be reconciled by cert-manager. The guard intentionally
does not depend on a mutable client declaration or its generated RoleBinding.

## 4. Switch the shared driver and roll out

- Resume/reconcile `cert-manager-csi-driver` and wait for the DaemonSet and
  CSIDriver registration. Check token requests identify the Pod's actual
  ServiceAccount. Keep the legacy PostgreSQL CSI driver until all legacy
  volumes are unmounted; remove its old Kustomization only after this check.
  If the parent Flux inventory prunes it earlier, suspend that parent or
  temporarily protect the old driver Kustomization from pruning.
- Resume each workload Kustomization after its authorization dependency is
  Ready. Verify the app's actual container names, mounted certificates and
  successful connections. Verify all new Pods use the single driver.
- Confirm the original database instance UIDs, data, and existing owner
  connection Secrets are intact. Remove any temporary prune protection.

There is deliberately no overlap between broad default approval and new
workload CSR privileges. This means the old driver can fail to renew or mount
a legacy workload certificate during the cutover. Existing certificates
remain valid until expiry; do not assume zero downtime. If certificates are
close to expiry, renew them before the window. Roll back by suspending
consumer reconciliations, removing new workload CSR grants before restoring
broad approval, and restoring the previous driver and manifests.

## 5. Required runtime acceptance tests

- Try a protected CSI volume with no label, an unknown label, mismatched
  identity, incorrect attributes, and an unauthorized container or device.
  All must be rejected even when the per-client binding is absent.
- Attempt to mutate database admission labels and add an ephemeral container
  mounting either database certificate. All must be rejected.
- Remove or change a client declaration while retaining its old CSR
  RoleBinding temporarily. It must not be able to request certificates from
  default-approved issuers. Check revocation of workload approval bindings
  and registry convergence separately: reconciliation is asynchronous and
  already issued certificates are not revoked by admission policy.
- Confirm positive and negative issuance, PostgreSQL and Dragonfly renewal,
  direct and tunnel mode, LiteLLM PKCS#12 conversion, and infrastructure
  certificate renewal. Verify the shared ResourceSet's actual rendered
  registry, not merely its source template.
- Test Flux instance readiness and ownership handoff on a staging cluster.

This is an operator-controlled staged migration, not an automatic zero-downtime
migration. The final-state Flux dependency graph orders registry bootstrap,
authorization provisioning and workload application; it cannot safely
orchestrate an upgrade from every possible pre-existing certificate state.
