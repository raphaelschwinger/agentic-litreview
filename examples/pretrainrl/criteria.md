# Screening instructions: "Pretraining in Deep Reinforcement Learning: A Review"

You screen candidate papers for a survey on **pretraining in deep reinforcement learning (RL)**.
The survey reviews methods in which a component of an RL agent is **pretrained on prior data
before the agent is trained on its downstream task**, and then reused (frozen, fine-tuned, or
zero-shot). For each candidate, decide **include**, **maybe**, or **exclude**.

## The four categories (what is pretrained)

| Code | Pretrained component | Typical examples |
|---|---|---|
| **PR** | Representation / visual encoder | R3M, VIP, MVP, VC-1, PVR (ImageNet/CLIP/Ego4D encoders used frozen or fine-tuned for RL or visuomotor policy learning); SSL pretraining on in-domain offline data (e.g. SGI, ATC pretraining); pretrained encoders inside world models |
| **PT** | Transition / dynamics / world model | APV (action-free video pretraining of a world model), world models pretrained on offline data or video, then used to learn a policy (e.g. in imagination); reward-free exploration that pretrains a world model (Plan2Explore) |
| **PRM** | Reward model | Rewards learned from demonstrations (IRL, GAIL, AIRL, T-REX), from human preferences (Christiano et al.), or from vision-language / video models (VLM-RM, LIV, Eureka, Motif), learned **before** the policy is optimized |
| **PP** | Policy / value function / skill prior | Behaviour-cloning or offline-RL pretraining followed by online RL (offline-to-online, e.g. AWAC, Cal-QL, RLPD-style); Decision Transformer-style sequence models; skill priors (SPiRL); unsupervised RL skill pretraining (DIAYN, URLB); policies pretrained from video with inferred/latent actions (VPT, LAPO, LAPA); generalist agents and vision-language-action models (Gato, RT-1/RT-2, OpenVLA, Octo, pi0) |

A paper can have several categories, e.g. `PR/PP`. Pick the one(s) matching the primary contribution.

## Inclusion criteria (all must hold)

- **I1** The downstream task is solved by deep RL, or by policy learning evaluated on sequential decision-making / control tasks (robotics, games, navigation, driving, continuous control). Imitation learning as the downstream learner is fine.
- **I2** There is a **dedicated pretraining phase** in which at least one agent component (representation, world model, reward model, policy, value function, skills) is trained on prior data (images, videos, demonstrations, offline trajectories, or reward-free self-collected data) **before** the downstream task is optimized, followed by reuse/adaptation.
- **I3** A policy is learned (explicit policy network or via a learned value function). Pretrained VLA/generalist policies count.
- **I4** It proposes a method, or is a systematic empirical study / analysis of pretraining for RL.
- **I5** English, 2015 to 2026.

## Exclusion criteria (any one excludes)

- **E1** Self-supervised / auxiliary losses only **jointly** with RL (e.g. CURL, SPR, DrQ data augmentation), with no separate pretraining phase.
- **E2** Actions only by online planning in a pretrained model, **no learned policy or value function** (e.g. pure MPC in a pretrained video model).
- **E3** Large language model RL fine-tuning / RLHF / alignment / reasoning for text tasks, **unless** it is about reward models for embodied or control tasks. LLM agents for text-only or web tasks are E3.
- **E4** Surveys, reviews, position papers, tutorials, benchmarks/datasets without a pretraining method, workshop summaries, theses that only summarize. **Not E4:** empirical studies or analyses *of pretraining for RL / visuomotor control* (e.g. "which pretraining data or objective helps robot learning?", "an unbiased look at datasets for visuo-motor pretraining"); these satisfy I4 and should be included.
- **E5** Not deep RL / not sequential decision making (e.g. pure computer vision, NLP, recommendation without RL, tabular RL, classical control without learning), or RL is used only as a tool in an unrelated domain (chip design, finance, networking, etc.) without contributing to pretraining for RL.

Other common exclusion reasons, using the closest criterion code:
- Pure offline RL with **no** subsequent online training, transfer or reuse (a new offline RL algorithm evaluated only offline) → `I2`.
- Plain multi-task / meta-RL / transfer between RL tasks trained from scratch, with no pretraining phase on prior data → `I2`.
- Sim-to-real or domain randomization only → `I2`.
- Standard imitation learning (BC from demonstrations) with **no** later RL fine-tuning or reuse as a prior, unless it is a large pretrained generalist/VLA policy or a pretrained representation study → `I2`.
- Using an LLM as a high-level planner or code generator for robots, with no pretrained component inside the RL agent and no reward generation → `I3`. (LLM-generated **reward functions** for RL, like Eureka, are PRM → include.)

## The include test (apply to every paper you consider including)

Being about robots, imitation learning, offline RL, VLAs or world models is **not enough**. A paper is an
include only if you can answer all three questions from the title/abstract:

1. **What is pretrained?** A representation/encoder, world model, reward model, or policy/value/skills.
2. **On what prior data, in a separate phase?** Images, videos, demonstrations, offline trajectories,
   preference data, or reward-free self-collected data, *before* the downstream task is trained.
3. **How is it reused for a downstream policy?** Frozen, fine-tuned (e.g. with RL), used to learn a policy
   in imagination, used as reward for RL, or deployed/prompted zero-shot as a pretrained policy.

The note of an include must state these answers compactly, e.g. `encoder on Ego4D -> frozen for RL`,
`BC on demos -> RL fine-tuning`, `VLA pretrained on OXE -> fine-tuned`. If one answer is missing or
unclear, the decision is **maybe** (plausible) or **exclude** (clearly absent). Typical excludes that
look similar but fail the test:
- a new offline RL algorithm evaluated only offline → `I2`;
- an imitation learning method (BC, diffusion policy, IL from observation) trained from scratch on task
  demonstrations, with no pretraining on broader prior data and no later RL → `I2`;
- an online RL method with demonstrations or LLM guidance but nothing pretrained → `I2`;
- an application of an existing VLA/robot system without a pretraining contribution or study → `I4`.

## Decisions

- **include**: clearly satisfies I1–I5 and no exclusion criterion applies.
- **maybe**: plausible but unclear from the available text (e.g. unclear whether there is a separate pretraining phase, or no abstract but a promising title). Use it for genuine uncertainty, not as a default.
- **exclude**: clearly violates at least one criterion. Give the most specific criterion code.

A missing abstract is **never** by itself a reason to exclude: judge the title, and use **maybe** if the
title suggests the paper could be in scope.

Be inclusive at the margin: when in doubt between include and maybe, choose maybe; between maybe and exclude on a paper that could be in scope, choose maybe. But most candidates are clearly out of scope and should be excluded confidently. Expect the majority of candidates to be excluded.
