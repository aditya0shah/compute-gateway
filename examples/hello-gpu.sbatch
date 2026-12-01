#!/bin/bash
# A one-minute test job. Set the account and partition for your cluster.
#SBATCH --job-name=gateway-hello
#SBATCH --account=YOUR_ACCOUNT
#SBATCH --partition=YOUR_GPU_PARTITION
#SBATCH --gpus=1
#SBATCH --time=00:05:00
#SBATCH --output=outputs/%j.log
set -euo pipefail
mkdir -p outputs
hostname > outputs/host.txt
nvidia-smi --query-gpu=name,memory.total --format=csv > outputs/gpu.csv || true
echo done > outputs/status.txt
