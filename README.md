# compute-gateway

Drive every machine you compute on from one laptop, and let coding agents do the same.

```
laptop ──ssh──▶ hub ──ssh──▶ cluster A (Slurm)
   ▲             │ └──ssh──▶ cluster B (Slurm)
   └── results ──┘           the hub's own GPU
```

- **The laptop** is the only machine you sit at. You, Claude Code, or Codex run commands here.
- **The hub** is an always-on machine you can SSH into, such as a lab desktop or a small server. The hub holds one shared SSH connection per target, so logins with passwords or MFA happen once, on the hub. Long-running watchers live on the hub, so closing the laptop stops nothing.
- **Targets** are the machines that do the work: Slurm clusters, a GPU box, the hub itself.

An agent picks a target by name, sends code, runs the job, and pulls the plots back to the laptop. Nobody opens a terminal on a cluster to look at results.

Python standard library and Bash only. Needs OpenSSH and rsync on the laptop and the hub.

## How it works

**Shared connections.** OpenSSH can keep one authenticated connection open and send later commands through it (`ControlMaster`). You run `hub login klone` once on the hub and answer the password and MFA prompts. Every later command, from you or any agent, reuses the connection with no prompt. Every command runs with `BatchMode=yes`, so a dropped connection fails fast with a fix (`hub login klone`) instead of hanging on a prompt no agent can answer.

**One verb set for every target.** `exec`, `push`, and `pull` take a target name. `hub` is a target too. Swapping a job from one cluster to another changes one word.

**Transfers through staging.** `push` copies the laptop folder to a fresh staging folder on the hub, then from the hub to the target. A failure on the second hop leaves a complete copy on the hub. Transfers merge into the destination and never delete. Uploads skip `.git`, `.env*`, keys, and virtual environments.

**Results come home.** An agent working on the hub fetches outputs from a target, then runs `hub deliver`, which copies them to your laptop under `TARGET/PROJECT/RUN/` and checks every file's size on the laptop. If the laptop is asleep, the delivery is queued (`hub pending`) and the hub keeps its copy. `hub deliver --retry` sends the queue later.

**Agent instructions, not a sync daemon.** Installing adds a skill for agents on the laptop and a workflow file for agents on the hub. Both say the same thing: fetching results is part of the job, send only what a person will look at (plots, videos, logs, metrics), and never claim a file reached the laptop until `deliver` succeeded.

## Install

### 1. On the hub

```sh
git clone https://github.com/aditya0shah/compute-gateway
cd compute-gateway
python3 install.py hub \
  --target klone=YOUR_USER@klone.hyak.uw.edu \
  --target tillicum=YOUR_USER@tillicum.hyak.uw.edu \
  --client YOU@YOUR_LAPTOP --client-root /Users/YOU/research/results
```

That prints the plan. Add `--apply` to write it. The command installs:

- `~/.local/bin/hub`, the helper every other piece calls.
- `~/.config/compute-gateway/targets`, the target list. `--target NAME=USER@HOST` also writes an SSH alias. `--target NAME` alone uses an alias already in your `~/.ssh/config`.
- `~/.config/compute-gateway/client`, where deliveries go.
- `~/.config/compute-gateway/AGENT_WORKFLOW.md` and a pointer to it in `~/.claude/CLAUDE.md` and `~/.codex/AGENTS.md`, for agents running on the hub.

Then log in to each target, in a terminal on the hub:

```sh
hub login klone      # answer the password and MFA prompts
hub targets          # klone  klone  open
```

For delivery, the hub needs key-based SSH to the laptop. On macOS, turn on **System Settings → General → Sharing → Remote Login**, then from the hub run `ssh-copy-id YOU@YOUR_LAPTOP`. A VPN such as Tailscale gives the laptop a stable address from anywhere.

### 2. On the laptop

```sh
git clone https://github.com/aditya0shah/compute-gateway
cd compute-gateway
python3 install.py client --hub-host YOUR_HUB --hub-user YOU_ON_HUB --apply
python3 gateway.py connect --interactive
compute-gateway status
```

This adds an SSH alias `hub`, the `compute-gateway` command in `~/.local/bin`, the agent skill in `~/.claude/skills` and `~/.agents/skills`, and a pointer in your global agent instructions. Keep the checkout where it is, since the command and skill link to it.

Existing SSH aliases with the same name stop the installer. Use `--keep-ssh` to keep yours.

## Use

```sh
compute-gateway status
compute-gateway exec klone 'squeue --me'
compute-gateway push klone ./my-project /gscratch/lab/me/my-project
compute-gateway exec klone 'cd /gscratch/lab/me/my-project && sbatch train.sbatch'
compute-gateway pull klone /gscratch/lab/me/my-project/outputs ./results/klone/my-project/run-1
compute-gateway hub pending
```

Or ask an agent:

> Train the policy in this repo on Klone with one A40 for at most two hours. Watch the job from the hub, and bring the loss curves and eval videos back here.

On the hub, the helper does the same work directly:

```sh
hub run klone 'squeue --me'
hub fetch klone /gscratch/lab/me/my-project/outputs ~/results/klone/my-project/run-1
hub deliver ~/results/klone/my-project/run-1 klone/my-project/run-1
```

## Limits

- Remote paths allow letters, digits, `/`, `.`, `_`, and `-`. Paths reach remote shells, and macOS's rsync can't protect odd characters.
- Clusters end shared connections on maintenance or reboot. Run `hub login` again. Submitted jobs keep running either way.
- `exec` runs any shell command on the target. Agent permission settings still apply on the laptop, but the gateway itself does not sandbox commands.

## Test

```sh
python3 -m unittest discover -s tests
```

The tests replace `ssh` and `rsync` with local stubs, so no network or cluster is needed.

## License

MIT
