param(
    [ValidateSet('shared-service', 'dedicated-service', 'delegated-user')]
    [string]$Profile = 'shared-service',
    [string]$Kubeconfig = '.local\kubeconfig'
)
$ErrorActionPreference = 'Stop'
$namespaces = @{
    'shared-service' = 'gateway-shared'
    'dedicated-service' = 'gateway-dedicated'
    'delegated-user' = 'gateway-user'
}
$namespace = $namespaces[$Profile]
kubectl --kubeconfig $Kubeconfig -n $namespace rollout status deployment/litellm --timeout=10m
if ($LASTEXITCODE) { exit $LASTEXITCODE }
kubectl --kubeconfig $Kubeconfig -n $namespace rollout status deployment/fastmcp --timeout=5m
if ($LASTEXITCODE) { exit $LASTEXITCODE }
kubectl --kubeconfig $Kubeconfig -n $namespace wait --for=condition=complete job/blob-seed --timeout=5m
if ($LASTEXITCODE) { exit $LASTEXITCODE }
kubectl --kubeconfig $Kubeconfig -n $namespace get services litellm fastmcp
exit $LASTEXITCODE
