# Deployment

Every push to `main` that passes CI deploys automatically ([`deploy.yml`](../.github/workflows/deploy.yml)):

1. Build the arm64 image natively and push it to ECR, tagged with the full commit SHA.
2. Send [`infra/deploy/deploy.sh`](../infra/deploy/deploy.sh) and the Compose files to the EC2 host with SSM Run Command.
3. On the host: load secrets from SSM Parameter Store into a tmpfs env file, check the EBS data volume is mounted, run `docker compose up --wait` (each app container applies pending migrations as it starts, and every app service must report healthy), and require `/healthz` to report the new SHA. If it doesn't, the previous image is started again.

AWS access is OIDC only, with no stored keys.

## Roll back

Run the **Deploy** workflow by hand with an older commit SHA. Its image is still in ECR, so nothing is rebuilt.

```sh
gh workflow run deploy.yml --ref main -f image_tag=<full-commit-sha>
```

## Infrastructure

The AWS resources, and how to reach the host and the UI over SSM, are described in [`infra/terraform`](../infra/terraform/README.md). Why stage 1 is a single instance: [ADR 0001](decisions/0001-stage1-single-ec2.md).
