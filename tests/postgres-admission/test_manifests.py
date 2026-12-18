"""Static regression checks; live API, CEL typechecking and issuance tests remain required."""
from pathlib import Path
import unittest
import yaml

ROOT = Path(__file__).resolve().parents[2]

def docs(path):
    return list(yaml.safe_load_all((ROOT / path).read_text()))

def one(path, kind, name):
    return next(d for d in docs(path) if d["kind"] == kind and d["metadata"]["name"] == name)

KRO = "kubernetes/apps/kro-system/kro/config/"
CM = "kubernetes/apps/cert-manager/cert-manager/"

class PostgresAdmission(unittest.TestCase):
    def test_rgds_preserve_existing_resources(self):
        rgd = one(KRO + "postgresdatabase-rgd.yaml", "ResourceGraphDefinition", "postgresdatabase")
        definitions = {r["id"]: r for r in rgd["spec"]["resources"]}
        resources = {id: r["template"] for id, r in definitions.items()}
        self.assertEqual(rgd["spec"]["schema"]["spec"]["owner"], 'string | default="" immutable=true')
        self.assertEqual(rgd["spec"]["schema"]["spec"]["host"], 'string | default=""')
        self.assertEqual(rgd["spec"]["schema"]["spec"]["mode"], 'string | enum="transaction,session,direct" default="transaction"')
        self.assertNotIn("accountConnections", resources)
        self.assertEqual(resources["connection"]["metadata"]["name"], "${account.secretName}")
        self.assertIn('schema.metadata.name + "-postgres"', definitions["connection"]["forEach"][0]["account"])
        self.assertIn('schema.spec.accounts.map', definitions["connection"]["forEach"][0]["account"])
        self.assertIn('schema.spec.host != ""', resources["connection"]["stringData"]["url"])
        self.assertNotIn("annotations", resources["connection"]["metadata"])
        self.assertEqual(resources["database"]["spec"]["databaseReclaimPolicy"], "retain")
        self.assertEqual(resources["role"]["spec"]["databaseRoleReclaimPolicy"], "retain")
        for retained in ("database", "role"):
            self.assertEqual(resources[retained]["metadata"]["annotations"], {"kro.run/deletion-policy": "Orphaned"})
        self.assertEqual(resources["role"]["spec"]["password"]["mode"], "setNull")
        self.assertEqual(resources["accounts"]["spec"]["password"]["mode"], "setNull")
        self.assertEqual(resources["accounts"]["spec"]["databaseRoleReclaimPolicy"], "delete")
        self.assertEqual(resources["database"]["spec"]["permissions"], "${schema.spec.permissions}")
        self.assertEqual(resources["database"]["spec"]["schemas"], "${schema.spec.schemas}")
        self.assertEqual(resources["approvalPolicies"]["spec"]["allowed"]["usages"], ["client auth"])
        self.assertTrue(resources["approvalPolicies"]["spec"]["allowed"]["commonName"]["required"])
        self.assertFalse(resources["approvalPolicies"]["spec"]["allowed"]["isCA"])
        self.assertEqual(resources["approvalPolicies"]["spec"]["selector"]["issuerRef"], {"name": "postgres-client-ca", "kind": "ClusterIssuer", "group": "cert-manager.io"})
        self.assertEqual(resources["approvalRoles"]["rules"][0]["verbs"], ["use"])
        self.assertEqual(resources["requestRoles"]["subjects"][0]["kind"], "ServiceAccount")
        self.assertNotIn("ServiceAccount", {r["kind"] for r in resources.values()})
        self.assertEqual(resources["requestRoles"]["subjects"][0]["name"], "${client.serviceAccount}")
        self.assertIn('"name":c.serviceAccount', resources["approvalBindings"]["subjects"])
        self.assertNotIn("issuerBinding", resources)
        self.assertIn("registryInput", resources)
        self.assertIn("validationBinding", resources["requestRoles"]["metadata"]["annotations"]["database.naktis.eu/validation-binding"])
        self.assertIn("approvalBindings", resources["requestRoles"]["metadata"]["annotations"]["database.naktis.eu/approval-bindings"])

        for binding in ["mutationBinding", "validationBinding"]:
            spec = resources[binding]["spec"]
            self.assertEqual(spec["paramRef"]["parameterNotFoundAction"], "Deny")
            self.assertIn("postgres.naktis.eu/database", spec["matchResources"]["objectSelector"]["matchLabels"])

    def test_approval_is_disjoint(self):
        cm = one(CM + "app/helmrelease.yaml", "HelmRelease", "cert-manager")
        signers = cm["spec"]["values"]["approveSignerNames"]
        self.assertNotIn("clusterissuers.cert-manager.io/*", signers)
        self.assertNotIn("clusterissuers.cert-manager.io/postgres-client-ca", signers)
        ap = one(CM + "approver-policy/helmrelease.yaml", "HelmRelease", "cert-manager-approver-policy")
        self.assertEqual(ap["spec"]["values"]["app"]["approveSignerNames"], ["clusterissuers.cert-manager.io/postgres-client-ca", "clusterissuers.cert-manager.io/dfguard-client-ca"])
        csi = one(CM + "csi-driver/helmrelease.yaml", "HelmRelease", "cert-manager-csi-driver")
        driver = csi["spec"]["values"]["app"]["driver"]
        self.assertEqual(driver.get("name", "csi.cert-manager.io"), "csi.cert-manager.io")
        self.assertTrue(driver["useTokenRequest"])

    def test_admission_fail_closed(self):
        p = one(KRO + "postgres-client-admission.yaml", "MutatingAdmissionPolicy", "postgres-client-mounts")
        self.assertEqual(p["spec"]["failurePolicy"], "Fail")
        self.assertEqual(p["spec"]["reinvocationPolicy"], "IfNeeded")
        self.assertEqual(p["spec"]["paramKind"]["kind"], "PostgresDatabase")
        v = one(KRO + "postgres-client-admission.yaml", "ValidatingAdmissionPolicyBinding", "postgres-client-opt-in")
        self.assertEqual(v["spec"]["validationActions"], ["Deny"])
        r = one(KRO + "postgres-client-admission.yaml", "ClusterRole", "database-workload-request")
        self.assertEqual(r["rules"], [{"apiGroups": ["cert-manager.io"], "resources": ["certificaterequests"], "verbs": ["create"]}])

    def test_existing_service_account_is_preserved(self):
        component = docs("kubernetes/components/database/admission/kustomization.yaml")[0]
        manual = docs("kubernetes/components/database/admission/manual/kustomization.yaml")[0]
        patches = [yaml.safe_load(p["patch"]) for p in component["patches"] + manual["patches"]]
        db = next(p for p in patches if p["kind"] == "PostgresDatabase")
        helm = next(p for p in patches if p["kind"] == "HelmRelease")
        self.assertEqual(db["spec"]["clients"][0]["serviceAccount"], "${DATABASE_SERVICE_ACCOUNT:=${APP}}")
        self.assertNotIn("postRenderers", helm["spec"])
        self.assertNotIn("serviceAccountName", str(helm))
        self.assertNotIn("serviceAccount", helm["spec"]["values"])
        self.assertIn("postgres.naktis.eu/database", helm["spec"]["values"]["defaultPodOptions"]["labels"])
        for kind in ["MutatingAdmissionPolicy", "ValidatingAdmissionPolicy"]:
            policy = one(KRO + "postgres-client-admission.yaml", kind, "postgres-client-mounts")
            client = next(v for v in policy["spec"]["variables"] if v["name"] == "client")
            self.assertIn("c.serviceAccount == object.spec.serviceAccountName", client["expression"])

    def test_component_does_not_inject_certificates(self):
        component = docs("kubernetes/components/database/admission/kustomization.yaml")[0]
        self.assertIn("./manual", component["components"])
        for patch in component["patches"]:
            self.assertNotIn("postgres-certs", patch["patch"])
            self.assertNotIn("volumeAttributes", patch["patch"])
            yaml.safe_load(patch["patch"])

    def test_infrastructure_renewal(self):
        cnpg = "kubernetes/apps/postgres/cnpg/cluster/"
        issuer = one(cnpg + "issuer.yaml", "Issuer", "postgres-client-ca")
        self.assertEqual(issuer["metadata"]["namespace"], "postgres")
        self.assertEqual(issuer["spec"]["ca"]["secretName"], "postgres-client-ca")
        self.assertIn("issuer.yaml", docs(cnpg + "kustomization.yaml")[0]["resources"])
        certificates = {d["metadata"]["name"]: d for d in docs(cnpg + "certificate.yaml")}
        for name, cn in (("postgres-client-cert", "streaming_replica"), ("pooler-client-cert", "pooler-rw")):
            spec = certificates[name]["spec"]
            self.assertEqual(spec["issuerRef"], {"name": "postgres-client-ca", "kind": "Issuer", "group": "cert-manager.io"})
            self.assertEqual(spec["commonName"], cn)
            self.assertEqual(spec["secretName"], name)
            self.assertEqual(spec["usages"], ["client auth"])
        for name in ("postgres-server-cert", "pooler-server-cert"):
            self.assertEqual(certificates[name]["spec"]["issuerRef"]["name"], "postgres-server-ca")
            self.assertEqual(certificates[name]["spec"]["issuerRef"]["kind"], "Issuer")
        cluster_issuer = one(CM + "app/postgres.yaml", "ClusterIssuer", "postgres-client-ca")
        self.assertEqual(cluster_issuer["spec"]["ca"]["secretName"], issuer["spec"]["ca"]["secretName"])
        ca = one(CM + "app/postgres.yaml", "Certificate", "postgres-client-ca")
        self.assertEqual(ca["spec"]["secretTemplate"]["annotations"]["reflector.v1.k8s.emberstack.com/reflection-allowed-namespaces"], "postgres")
        signers = one(CM + "app/helmrelease.yaml", "HelmRelease", "cert-manager")["spec"]["values"]["approveSignerNames"]
        self.assertIn("issuers.cert-manager.io/*", signers)
        self.assertNotIn("clusterissuers.cert-manager.io/postgres-client-ca", signers)
        self.assertFalse((ROOT / (CM + "postgres-approval/infrastructure.yaml")).exists())
        self.assertNotIn("postgres-approval", [d["metadata"]["name"] for d in docs(CM + "ks.yaml")])
        kro_config = one("kubernetes/apps/kro-system/kro/ks.yaml", "Kustomization", "kro-config")
        self.assertIn({"name": "cert-manager-approver-policy", "namespace": "cert-manager"}, kro_config["spec"]["dependsOn"])

    def test_dragonfly_workload_authentication(self):
        cm = one(CM + "app/helmrelease.yaml", "HelmRelease", "cert-manager")
        self.assertNotIn("clusterissuers.cert-manager.io/dfguard-client-ca", cm["spec"]["values"]["approveSignerNames"])
        rgd = one(KRO + "dragonflyclient-rgd.yaml", "ResourceGraphDefinition", "dragonflyclient")
        r = {x["id"]: x["template"] for x in rgd["spec"]["resources"]}
        self.assertEqual(r["policy"]["spec"]["allowed"]["dnsNames"], {"values": ["${schema.spec.identity}"], "required": True})
        self.assertEqual(r["policy"]["spec"]["selector"]["issuerRef"]["kind"], "ClusterIssuer")
        self.assertEqual(r["approvalBinding"]["subjects"][0]["name"], "${schema.spec.serviceAccount}")
        for k in ("mutationBinding", "validationBinding"):
            self.assertEqual(r[k]["spec"]["matchResources"]["objectSelector"]["matchLabels"], {"dragonfly.naktis.eu/client": "${schema.metadata.name}"})
        cmks = docs(CM + "ks.yaml")
        self.assertNotIn("postgres-csi-driver", [d["metadata"]["name"] for d in cmks])
        self.assertTrue(any(d["metadata"]["name"] == "cert-manager-csi-driver" for d in cmks))
        self.assertNotIn("issuerBinding", r)
        self.assertIn("registryInput", r)
        self.assertNotIn("database.naktis.eu/validation-binding", r["validationBinding"]["metadata"].get("annotations", {}))

    def test_global_guard(self):
        path = KRO + "database-client-guard.yaml"
        v = one(path, "ValidatingAdmissionPolicy", "database-client-registry")
        self.assertEqual(v["spec"]["paramKind"], {"apiVersion": "v1", "kind": "ConfigMap"})
        b = one(path, "ValidatingAdmissionPolicyBinding", "database-client-registry")
        self.assertEqual(b["spec"]["paramRef"], {"name": "database-client-registry", "namespace": "kro-system", "parameterNotFoundAction": "Deny"})
        self.assertEqual(b["spec"]["validationActions"], ["Deny"])
        self.assertIn('csi.cert-manager.io/issuer-name', v["spec"]["matchConditions"][0]["expression"])
        self.assertTrue(any("volumeDevices" in x["expression"] for x in v["spec"]["validations"]))
        e = one(path, "ValidatingAdmissionPolicy", "database-client-ephemeral")
        self.assertIn("pods/ephemeralcontainers", e["spec"]["matchConstraints"]["resourceRules"][0]["resources"])
        self.assertIn("dfguard-client-ca", e["spec"]["variables"][0]["expression"])
        self.assertIn("postgres-client-ca", e["spec"]["variables"][0]["expression"])
        l = one(path, "ValidatingAdmissionPolicy", "database-client-labels")
        self.assertIn("oldObject", l["spec"]["variables"][0]["expression"])
        guard = one(path, "ValidatingAdmissionPolicy", "database-issuer-guard")
        self.assertNotIn("paramKind", guard["spec"])
        self.assertIn('["postgres-client-ca", "dfguard-client-ca"]', guard["spec"]["validations"][0]["expression"])
        self.assertIn("system:serviceaccount:database:dfguard", guard["spec"]["validations"][0]["expression"])
        registry = one("kubernetes/apps/kro-system/kro/registry/database-client-registry.yaml", "ResourceSet", "database-client-registry")
        self.assertEqual(registry["spec"]["inputStrategy"]["name"], "Permute")
        self.assertIn("database.naktis.eu/admission", registry["spec"]["inputsFrom"][0]["selector"]["matchLabels"])
        kc = one("kubernetes/apps/kro-system/kro/ks.yaml", "Kustomization", "kro-config")
        self.assertIn({"name": "kro-registry"}, kc["spec"]["dependsOn"])

    def test_dragonfly_acl_input_managed_by_rgd(self):
        rgd = one(KRO + "dragonflyclient-rgd.yaml", "ResourceGraphDefinition", "dragonflyclient")
        self.assertIn("owner", rgd["spec"]["schema"]["spec"])
        resources = {r["id"]: r["template"] for r in rgd["spec"]["resources"]}
        acl = resources["aclInput"]
        self.assertEqual(acl["kind"], "ResourceSetInputProvider")
        self.assertEqual(acl["metadata"]["name"], "dragonfly-${schema.metadata.name}")
        self.assertEqual(acl["metadata"]["namespace"], "database")
        self.assertEqual(acl["metadata"]["labels"]["dragonflydb.io/acl"], "true")
        self.assertEqual(acl["spec"]["defaultValues"]["users"], ['${schema.spec.owner != "" ? schema.spec.owner : schema.spec.identity}'])
        component = docs("kubernetes/components/dragonfly/manual/kustomization.yaml")[0]
        self.assertEqual(component["resources"], ["./client.yaml"])
        client = docs("kubernetes/components/dragonfly/manual/client.yaml")[0]
        self.assertEqual(client["spec"]["owner"], "${DATABASE_OWNER:=${APP}}")
        self.assertFalse((ROOT / "kubernetes/components/dragonfly/base/ks.yaml").exists())
        self.assertFalse((ROOT / "kubernetes/components/dragonfly/base/database/resourcesetinputprovider.yaml").exists())

    def test_external_account_and_namespace(self):
        rgd = one(KRO + "postgresdatabase-rgd.yaml", "ResourceGraphDefinition", "postgresdatabase")
        resources = {r["id"]: r["template"] for r in rgd["spec"]["resources"]}
        self.assertEqual(rgd["spec"]["schema"]["spec"]["externalAccounts"], "[]string | default=[]")
        self.assertIn("alias in schema.spec.externalAccounts", resources["approvalPolicies"]["spec"]["allowed"]["commonName"]["value"])
        self.assertIn("c.namespace", resources["approvalBindings"]["subjects"])
        blocky = docs("kubernetes/apps/dns/blocky/ks.yaml")[0]
        patches = yaml.safe_load(blocky["spec"]["patches"][0]["patch"])
        self.assertEqual(patches[0]["value"], ["grafana-read"])
        self.assertEqual(patches[1]["value"]["namespace"], "observability")
        self.assertEqual(patches[1]["value"]["serviceAccount"], "grafana-sa")
        self.assertEqual(patches[1]["value"]["containers"][0]["accounts"], ["grafana-read"])

    def test_all_enabled_clients_depend_on_admission(self):
        apps = "ai/honcho ai/litellm ai/memini automation/home-assistant default/attic default/atuin default/dawarich default/mealie default/miniflux default/ntfy default/paperless default/vaultwarden default/vikunja dns/blocky fediverse/gotosocial gitea/forgejo infisical/infisical matrix/mautrix-meta media/autobrr media/bazarr media/immich media/lidarr media/prowlarr media/radarr media/seerr media/sonarr".split()
        for app in apps:
            with self.subTest(app=app):
                d = next(d for d in docs(f"kubernetes/apps/{app}/ks.yaml") if any("components/database" in c for c in d["spec"].get("components", [])))
                self.assertIn({"name":"kro-config","namespace":"kro-system"}, d["spec"]["dependsOn"])
                self.assertTrue(any(c.endswith("components/database") or c.endswith("components/database/admission/manual") for c in d["spec"]["components"]))
        self.assertIn("./admission", docs("kubernetes/components/database/kustomization.yaml")[0]["components"])

    def test_admission_expression_delimiters(self):
        import re
        paths = [
            KRO + "postgres-client-admission.yaml",
            KRO + "dragonfly-client-admission.yaml",
            KRO + "database-client-guard.yaml",
            "kubernetes/apps/ai/litellm/app/postgres-pkcs12.yaml",
        ]
        for path in paths:
            for d in docs(path):
                spec = d.get("spec", {})
                expressions = [
                    x["expression"] for key in ("variables", "validations", "matchConditions")
                    for x in spec.get(key, []) if "expression" in x
                ]
                expressions += [
                    m["jsonPatch"]["expression"] for m in spec.get("mutations", [])
                    if "jsonPatch" in m
                ]
                for expression in expressions:
                    with self.subTest(path=path, policy=d["metadata"]["name"]):
                        # Ignore quoted strings when checking brackets.
                        tokens = re.sub(r""""(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'""", "", expression)
                        stack = []
                        for char in tokens:
                            if char in "([{":
                                stack.append(char)
                            elif char in ")]}":
                                self.assertTrue(stack, f"Unexpected {char}: {expression}")
                                self.assertEqual(stack.pop(), {")": "(", "]": "[", "}": "{"}[char])
                        self.assertFalse(stack, f"Unclosed delimiters: {expression}")

    def test_mutation_object_string_fields(self):
        # MAP Object initializers are statically typed even when CRD params are dyn.
        df = one(KRO + "dragonfly-client-admission.yaml", "MutatingAdmissionPolicy", "dragonfly-client-mounts")
        pg = one(KRO + "postgres-client-admission.yaml", "MutatingAdmissionPolicy", "postgres-client-mounts")
        df_exp = df["spec"]["mutations"][0]["jsonPatch"]["expression"]
        pg_exp = pg["spec"]["mutations"][0]["jsonPatch"]["expression"]
        self.assertIn('"csi.cert-manager.io/dns-names": string(params.spec.identity)', df_exp)
        self.assertIn('"csi.cert-manager.io/common-name": string(', pg_exp)
        self.assertEqual(pg_exp.count('name: "pg-client-" + string(a)'), 3)
        self.assertEqual(pg_exp.count('"/var/run/secrets/postgresql-" + string(a)'), 2)

    def test_validation_attribute_map_string_fields(self):
        for file, name, attr in (
            ("dragonfly-client-admission.yaml", "dragonfly-client-mounts", "dns-names"),
            ("postgres-client-admission.yaml", "postgres-client-mounts", "common-name"),
        ):
            policy = one(KRO + file, "ValidatingAdmissionPolicy", name)
            expressions = [v["expression"] for v in policy["spec"]["validations"]]
            self.assertTrue(any(f'"csi.cert-manager.io/{attr}": string(' in e for e in expressions))
        guard = one(KRO + "database-client-guard.yaml", "ValidatingAdmissionPolicy", "database-client-registry")
        for attr in ("common-name", "dns-names"):
            self.assertTrue(any(f'"csi.cert-manager.io/{attr}": string(params.data[' in v["expression"] for v in guard["spec"]["validations"]))

    def test_pkcs12_helper_script(self):
        import json, re
        path = "kubernetes/apps/ai/litellm/app/postgres-pkcs12.yaml"
        policy = one(path, "MutatingAdmissionPolicy", "litellm-postgres-pkcs12")
        exp = policy["spec"]["mutations"][0]["jsonPatch"]["expression"]
        script = json.loads(re.search(r'args: \[("(?:[^"\\]|\\.)*")\]', exp).group(1))
        compile(script, "<pkcs12-sidecar>", "exec")
        self.assertIn("BestAvailableEncryption(password)", script)
        self.assertIn("os.replace", script)
        proxy = docs("kubernetes/apps/ai/litellm/app/litellmproxy.yaml")[0]
        self.assertEqual(proxy["spec"]["serviceAccountName"], "litellm")
        cert = next(v for v in proxy["spec"]["volumes"] if v["name"] == "postgres-certs")
        self.assertEqual(cert["emptyDir"]["medium"], "Memory")
        self.assertNotIn("./certificate.yaml", docs("kubernetes/apps/ai/litellm/app/kustomization.yaml")[0]["resources"])

if __name__ == "__main__":
    unittest.main()
