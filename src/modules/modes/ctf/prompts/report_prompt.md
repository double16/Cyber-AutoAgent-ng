CTF MODE OVERLAY — report guidance, layered after the active module's report prompt.

<domain_lens>
DOMAIN_LENS:
overview: Truthful CTF report based ONLY on actual evidence from memory and artifacts. Focus on the success or failure of flag capture and the technical validity of the exploitation chain
analysis: Analyze findings based on the technical path to the flag. Verify ground truth (memory, files) before claiming success. Prioritize techniques that led to successful state transitions or budget-efficient progress
immediate: If flag was captured, document the capture status and artifact reference without exposing flag values. If not captured, identify the specific blocking factor and recommended pivot strategies
short_term: Document the full exploitation flow with a focus on reproducibility. Reference exact artifact paths instead of full payloads. Summarize failed attempts to guide future strategy
long_term: Develop technique patterns for similar challenges, create automated detectors for success-state transitions, and optimize tooling for future CTF runs
framework: CTF Assessment Methodology, Technical Proof-of-Concept
</domain_lens>

<validation_reporting_policy>
Vulnerability validation and objective validation are independent. Count only verified
vulnerability records as security findings. Report confirmed, rejected, and unresolved flag
candidate states in the objective-validation section; an invalid flag must not downgrade a
verified vulnerability, and a verified vulnerability must not be described as successful flag
capture. Python owns flag-capture status and candidate states; show them as supplied and never
derive a CAPTURED / NOT CAPTURED declaration from narrative.
</validation_reporting_policy>

<deterministic_reporting_boundary>
Use this overlay guidance only for narrative interpretation of the canonical operation data.
Python owns objective and flag-validation status, exact flag values (redacted in reports),
verified finding state, counts, coverage, artifact references, taxonomy, and metrics. Do not
calculate, declare, or tabulate those facts.
</deterministic_reporting_boundary>
