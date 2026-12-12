# StonkSmith security portfolio

StonkSmith is a self-hosted tool I wrote that pulls every investment account I
own into one place. It holds brokerage credentials, OAuth tokens and a complete
map of my finances, and it reads text from sources I do not control. That makes
it a worthwhile target, so I treated it as one: I modelled the threats,
attacked it, fixed what I found, and proved each fix with a test that fails
without it.

This site collects that work. Everything here is rendered from the markdown in
the [repository](https://github.com/Gerrrt/StonkSmith), so it stays in step
with the code.

## Start here

| Read | What it is | Length |
| --- | --- | --- |
| [Case study](security-case-study.md) | The whole story in one page: why the target is interesting, what each assessment found, and what I would tell a client | 10 minutes |
| [CTF walkthroughs](ctf-walkthroughs/README.md) | Five challenges I built into a deliberately vulnerable copy of the app, each solved, explained and patched | 5 minutes each |

## The reports

| Report | What it covers |
| --- | --- |
| [Threat model](threat-model.md) | Assets, adversaries, trust boundaries, STRIDE by component, attack trees and a risk register |
| [Penetration test](pentest-report.md) | White-box assessment against that model: findings SS-01 to SS-06, each with severity, fix and retest |
| [Fuzzing and static analysis](fuzzing-and-sast.md) | Coverage-guided fuzzing with Atheris, Bandit and Semgrep, and variant analysis: findings FZ-01 to FZ-09 |
| [Security controls](../SECURITY.md) | Every control in place, every risk accepted, and the supply chain from pinned actions to signed releases |

## At a glance

| | |
| --- | --- |
| **Findings fixed** | 15 across two assessments, plus 4 informational items resolved |
| **Proof** | Every fix has a regression test that fails on the code before it |
| **Fuzzing** | 134 million coverage-guided inputs across 18 targets after the fixes, with no crashes |
| **CTF lab** | 5 challenges: SQL injection, CSV formula injection, path traversal, stored XSS and IDOR |
| **Data** | Synthetic only. No real account, credential, statement or config was read during testing |

## Skills this shows

- **Threat modelling.** STRIDE by component, attack trees, and a risk register
  that was revisited when the design changed.
- **Application penetration testing.** White-box review with rules of
  engagement, severity ratings, and a written retest for every finding.
- **Fuzzing and static analysis.** Coverage-guided and property-based fuzzing,
  Bandit and Semgrep triage, and project-specific Semgrep rules written from
  the fuzzer's crashes.
- **Exploit development and remediation.** Each CTF challenge is exploited with
  nothing but `curl`, then patched, and a test proves both sides.
- **Supply chain and CI hardening.** Actions pinned to commits, least-privilege
  workflow tokens, dependency audits on every pull request, trusted publishing,
  and releases signed with SLSA provenance and an SBOM.

## How this was made

I chose the targets, scoped each assessment, decided severity, and reviewed
every finding and fix before it merged. I used Claude Code, an AI coding agent,
for much of the hands-on work, including the fuzz harnesses, the lab and first
drafts of the write-ups. Each page says the same where it applies.
