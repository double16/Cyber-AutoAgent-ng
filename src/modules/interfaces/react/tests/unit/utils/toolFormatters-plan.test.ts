import { describe, it, expect } from '@jest/globals';

describe('TOON plan preview helper', () => {
  it('parses plan_overview blocks into readable preview', async () => {
    const mod: any = await import('../../../src/utils/toolFormatters.js');
    const { getToonPlanPreview } = mod;

    const content = `plan_overview[1]{objective,total_phases}:
  Harden payments portal,3
plan_constraints[2]{constraint}:
  Use non-destructive checks
  Keep requests within the authorized target
plan_phases[3]{id,title,terminal_status,criteria}:
  1,Recon,done,map services
  2,Testing,unevaluated,validate IDOR
  3,Exploit,unevaluated,extract flag`;

    const preview = getToonPlanPreview(content);
    expect(preview).toContain('Harden payments portal');
    expect(preview).toContain('3 phases');
    expect(preview).toContain('Testing');
  });

  it('returns null for non-plan content', async () => {
    const mod: any = await import('../../../src/utils/toolFormatters.js');
    const { getToonPlanPreview } = mod;
    expect(getToonPlanPreview('random note')).toBeNull();
  });
});
