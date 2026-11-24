# VPS access and deployment status

Last checked: 2026-11-24 (Asia/Saigon)

## Current production

The public site resolves to `3.26.114.153` and is currently hosted on the AWS VPS. The SSH account used successfully is `ubuntu`.

| Component | Production commit | Local `main` commit | Local commits ahead of `origin/main` |
| --- | --- | --- | ---: |
| FE | `6d1bbefb9f407469425d0b67eb24b27b7f47aecb` | `2a1c9df2b4b41867542046a38276e9872e36bfca` | 8 |
| BE | `49bdf0b563d07658536c9a5ca4bacb968f5125a5` | `8fa4e99d4b4b6672563119b0d3cb8ec22c392e89` | 21 |

At this check, the production commits match GitHub `origin/main`. The local `main` branches contain newer commits, and both local working trees also have additional uncommitted changes. Those newer local commits and working tree changes are not deployed to customers.

The latest successful GitHub Actions deployments observed were on 2026-11-05:

- FE workflow run `42022112969`, commit `6d1bbef`.
- BE workflow run `42022156310`, commit `49bdf0b`.

## Temporary AWS SSH access

The current machine has connected successfully with this legacy key file and account:

```powershell
ssh -i "$env:USERPROFILE/Downloads/key-pair-aws.pem" -o BatchMode=yes -o StrictHostKeyChecking=yes ubuntu@3.26.114.153
```

`fast-api-key.pem` was also checked and did not authenticate. Do not copy either private key into this repository, this document, logs, or chat. The AWS key is temporary and the user plans to move this service to Cloudflare, so confirm the migration status before relying on this host or key. Update or replace this section after the Cloudflare cutover.

GitHub Actions uses the repository secrets `SERVER_HOST`, `SERVER_USER`, and `SSH_PRIVATE_KEY` for deployment. GitHub CLI can list secret names but cannot reveal their values. The public DNS address observed during this check was `3.26.114.153`.

## Read-only health checks

On the VPS, the deployment directories are `/opt/interviewly-fe` and `/opt/interviewly-be`.

```bash
git -C /opt/interviewly-fe rev-parse HEAD
git -C /opt/interviewly-be rev-parse HEAD
pm2 status interviewly-fe
cd /opt/interviewly-be && docker compose ps
curl -i http://127.0.0.1:3000/
curl -i http://127.0.0.1:8000/health
```

At the last check, FE returned HTTP 200, the BE health endpoint reported `status: ok`, `database: up`, and `redis: up`. PM2 showed `interviewly-fe` online. The running Compose project had API, PostgreSQL, and Redis services, with PostgreSQL healthy.

## GitHub CLI checks

Run these locally from an authenticated `gh` session to compare remote main and inspect deployment history. Secret values remain unavailable through the CLI.

```powershell
gh run list -R NhatLe8504/FE-Interviewly --limit 5
gh run list -R NhatLe8504/BE-Interviewly --limit 5
gh secret list -R NhatLe8504/FE-Interviewly
gh secret list -R NhatLe8504/BE-Interviewly
```
