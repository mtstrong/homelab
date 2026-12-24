# MyFitnessPal MCP server

Runs [mfp-mcp](https://github.com/Mason-Levyy/myfitnesspal-mcp) so Claude can read and edit the
MyFitnessPal diary, at `https://mfp.tehmatt.com/mcp`.

The server has no login of its own. Traefik checks a password (basic auth), and a NetworkPolicy lets
only Traefik reach the pod. The password and the MyFitnessPal cookie are never stored in git.

## Setup

1. Push to `main` and wait for the "MyFitnessPal MCP - Build & Push" workflow. The first time, make the
   `mfp-mcp` package public in its GitHub package settings, or the cluster can't pull it.

2. Point `mfp.tehmatt.com` at Traefik (`192.168.2.125`) in internal DNS. Don't add a public record.

3. Create the password, on a Linux shell with `kubectl`. Save the `Basic ...` line it prints:

   ```bash
   PW=$(openssl rand -hex 32)
   kubectl create namespace mfp-mcp --dry-run=client -o yaml | kubectl apply -f -
   kubectl -n mfp-mcp create secret generic mfp-mcp-basic-auth \
     --from-literal=users="claude:$(openssl passwd -apr1 "$PW")"
   echo "Basic $(printf 'claude:%s' "$PW" | base64 -w0)"
   ```

4. Deploy: `kubectl apply -f kubernetes/argocd/apps/mfp-mcp.yaml`

5. Connect MyFitnessPal. Paste the `__Secure-next-auth.session-token` cookie when prompted:

   ```bash
   kubectl -n mfp-mcp exec -it deploy/mfp-mcp -- mfp-mcp auth
   ```

6. On the PC running Claude Code, set the `MFP_MCP_AUTH` user environment variable to the whole
   `Basic ...` line, restart VS Code, and add this server to `.mcp.json`:

   ```json
   {
     "mcpServers": {
       "myfitnesspal": {
         "type": "http",
         "url": "https://mfp.tehmatt.com/mcp",
         "headers": { "Authorization": "${MFP_MCP_AUTH}" }
       }
     }
   }
   ```

## Maintenance

- **Check the login:** `kubectl -n mfp-mcp exec deploy/mfp-mcp -- mfp-mcp auth --check`. It renews
  itself when used at least every 30 days; otherwise repeat step 5.
- **Upgrade:** change the version in `apps/mfp-mcp/requirements.txt`, let the image build, then change
  the tag in `deployment.yaml`.
- **Known issue in 0.6.0:** "150 grams" can be logged as 150 servings. Check amounts before approving.
