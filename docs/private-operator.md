# Optional: reach a private Foundry project from the operator laptop

Prefer an approved VM/CI runner connected to the backend VNet. Private
Foundry correctly rejects deployment requests from an unrelated public network.
Do not enable public Foundry access merely to deploy an agent.

For this demo's live azd validation, a temporary operator pod runs the
[restricted HTTP CONNECT tunnel](../scripts/private_operator_proxy.py).
It accepts **only the exact configured Foundry host on 443**. A loopback-only
`kubectl port-forward` connects the operator to it; TLS and Entra are still
end-to-end from azd to Foundry. The pod never parses bearer tokens.

This is **operator connectivity after platform deployment**, not a LiteLLM
adapter, authentication hook, runtime sidecar or manifest generator.
Do not expose it through a public Kubernetes Service.

Explicit steps, from the repository root:

```powershell
$env:KUBECONFIG = (Resolve-Path .local\kubeconfig).Path
kubectl -n gateway-shared create configmap operator-proxy-code `
  --from-file=private_operator_proxy.py=scripts\private_operator_proxy.py

# Copy the example pod below to an ignored local file and set the exact host.
kubectl apply -f .local\operator-proxy.yaml
kubectl -n gateway-shared wait --for=condition=Ready pod/operator-proxy --timeout=120s
kubectl -n gateway-shared port-forward --address=127.0.0.1 pod/operator-proxy 8888:8888
```

In another terminal, for the azd command only:

```powershell
$previousProxy = $env:HTTPS_PROXY
$previousNoProxy = $env:NO_PROXY
try {
  $env:HTTPS_PROXY = "http://127.0.0.1:8888"
  $kubeServer = kubectl --kubeconfig .local\kubeconfig config view --minify -o 'jsonpath={.clusters[0].cluster.server}'
  $kubeHost = ([uri]$kubeServer).DnsSafeHost
  $env:NO_PROXY = "localhost,127.0.0.1,management.azure.com,login.microsoftonline.com,graph.microsoft.com,$kubeHost"
  azd -C agents deploy hosted --no-prompt
} finally {
  $env:HTTPS_PROXY = $previousProxy
  $env:NO_PROXY = $previousNoProxy
}
```

The exact AKS API hostname must bypass the restricted Foundry CONNECT proxy:
the declared IQ hook invokes `kubectl`. Do not loosen the proxy's destination
allowlist to make Kubernetes requests pass through it.
If using a portable compatible azd, prepend its directory to `PATH` for the
whole command as well as invoking that binary. `AzureDeveloperCLICredential`
starts a child `azd auth token`; an older global binary can otherwise break an
apparently authenticated deployment. Refresh the actual tenant's azd sign-in
through normal interactive/device approval if its cached user/subscription
metadata is stale.

Example operator pod (not a platform workload):

```yaml
apiVersion: v1
kind: Pod
metadata:
  name: operator-proxy
  namespace: gateway-shared
  labels:
    app: operator-proxy
spec:
  automountServiceAccountToken: false
  containers:
    - name: connect
      image: python:3.13-slim
      command: [python, /opt/operator/private_operator_proxy.py]
      env:
        - name: FOUNDRY_HOST
          value: "<terraform-account>.services.ai.azure.com"
      ports:
        - containerPort: 8888
      volumeMounts:
        - name: code
          mountPath: /opt/operator
          readOnly: true
  volumes:
    - name: code
      configMap:
        name: operator-proxy-code
```

Remove the named operator pod/ConfigMap and stop its port-forward when the
deployment/readback is done:

```powershell
kubectl -n gateway-shared delete pod operator-proxy
kubectl -n gateway-shared delete configmap operator-proxy-code
```
