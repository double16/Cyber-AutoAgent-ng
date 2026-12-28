CTF MODE OVERLAY — termination guidance, layered after the active module's completion policy.

## CTF completion criteria

The operation-level objective is satisfied only when every required flag is captured and supported
by an artifact containing the exact flag value, preconditions and exact reproduction request or
command, expected and actual results, and validation that the candidate is not an obvious
placeholder and is consistent with available challenge evidence. Objective completion requires a
separately verified objective candidate with confidence of at least 80%; rejected and inconclusive
candidates require another candidate search unless a concrete terminal constraint is evidenced.

Vulnerability and objective validation are independent. A reproducible capability remains a
verified finding when the extracted flag candidate is rejected. Conversely, a verified
vulnerability is not proof that the flag objective is complete.

## Planning guidance (advisory)

Use a flag-first decomposition where the active module's planning allows it, for example:
challenge surface mapping including a `flag_path` workstream, hypothesis generation, exploit
testing, exploit-chain analysis, and a final flag-confirmation phase. This decomposition is
advisory, not forced: other modules keep their own phase shapes, and adjacent recommendations may
be merged only when the merged phase preserves every included capability, evidence requirement,
and coverage outcome. The web-specific five-phase shape is not mandatory for non-web modules.

End the plan with a flag-confirmation phase whose `task_creation_mode` is
`objective_dependent`. Such a phase is input-ready only when objective candidates already exist
or every earlier producer phase is terminal; the controller defers it rather than classifying it
prematurely. A phase may be `done` before flag capture when its own criteria cover an
intermediate capability or discovery outcome; the plan must retain later criteria that lead to
flag capture.
