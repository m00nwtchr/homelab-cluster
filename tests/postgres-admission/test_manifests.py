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
        self.assertEqual(resources["approvalPolicies"]["spec"]["selector"]["issuerRef"]["name"], "postgres-workload-ca")
        self.assertEqual(resources["approvalRoles"]["rules"][0]["verbs"], ["use"])
        self.assertEqual(resources["requestRoles"]["subjects"][0]["kind"], "ServiceAccount")
        self.assertNotIn("ServiceAccount", {r["kind"] for r in resources.values()})
        self.assertEqual(resources["requestRoles"]["subjects"][0]["name"], "${client.serviceAccount}")
        self.assertIn('"name":c.serviceAccount', resources["approvalBindings"]["subjects"])
        self.assertIn("issuerBinding.metadata.name", resources["requestRoles"]["metadata"]["annotations"]["postgres.naktis.eu/issuer-guard"])
        self.assertEqual(resources["issuerBinding"]["spec"]["policyName"], "postgres-client-issuer")
        self.assertEqual(resources["issuerBinding"]["spec"]["paramRef"]["parameterNotFoundAction"], "Deny")

        for binding in ["mutationBinding", "validationBinding"]:
            spec = resources[binding]["spec"]
            self.assertEqual(spec["paramRef"]["parameterNotFoundAction"], "Deny")
            self.assertIn("postgres.naktis.eu/database", spec["matchResources"]["objectSelector"]["matchLabels"])

    def test_approval_is_disjoint(self):
        cm = one(CM + "app/helmrelease.yaml", "HelmRelease", "cert-manager")
        signers = cm["spec"]["values"]["approveSignerNames"]
        self.assertNotIn("clusterissuers.cert-manager.io/*", signers)
        self.assertNotIn("clusterissuers.cert-manager.io/postgres-workload-ca", signers)
        ap = one(CM + "approver-policy/helmrelease.yaml", "HelmRelease", "cert-manager-approver-policy")
        self.assertEqual(ap["spec"]["values"]["app"]["approveSignerNames"], ["clusterissuers.cert-manager.io/postgres-workload-ca"])
        csi = one(CM + "postgres-csi-driver/helmrelease.yaml", "HelmRelease", "postgres-csi-driver")
        driver = csi["spec"]["values"]["app"]["driver"]
        self.assertEqual(driver["name"], "postgres.csi.cert-manager.io")
        self.assertTrue(driver["useTokenRequest"])

    def test_admission_fail_closed(self):
        p = one(KRO + "postgres-client-admission.yaml", "MutatingAdmissionPolicy", "postgres-client-mounts")
        self.assertEqual(p["spec"]["failurePolicy"], "Fail")
        self.assertEqual(p["spec"]["reinvocationPolicy"], "IfNeeded")
        self.assertEqual(p["spec"]["paramKind"]["kind"], "PostgresDatabase")
        v = one(KRO + "postgres-client-admission.yaml", "ValidatingAdmissionPolicyBinding", "postgres-client-opt-in")
        self.assertEqual(v["spec"]["validationActions"], ["Deny"])
        r = one(KRO + "postgres-client-admission.yaml", "ClusterRole", "postgres-workload-request")
        self.assertEqual(r["rules"], [{"apiGroups": ["cert-manager.io"], "resources": ["certificaterequests"], "verbs": ["create"]}])

    def test_existing_service_account_is_preserved(self):
        component = docs("kubernetes/components/database/admission/kustomization.yaml")[0]
        patches = [yaml.safe_load(p["patch"]) for p in component["patches"]]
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
        issuer = one(KRO + "postgres-client-admission.yaml", "ValidatingAdmissionPolicy", "postgres-client-issuer")
        self.assertEqual(issuer["spec"]["paramKind"]["kind"], "PostgresDatabase")
        self.assertIn("c.serviceAccount", issuer["spec"]["validations"][0]["expression"])

    def test_component_does_not_inject_certificates(self):
        component = docs("kubernetes/components/database/admission/kustomization.yaml")[0]
        self.assertIn("../manual", component["components"])
        for patch in component["patches"]:
            self.assertNotIn("postgres-certs", patch["patch"])
            self.assertNotIn("volumeAttributes", patch["patch"])
            yaml.safe_load(patch["patch"])

if __name__ == "__main__":
    unittest.main()
