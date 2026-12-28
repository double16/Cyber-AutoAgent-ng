import React from 'react';
import TestRenderer, {ReactTestRenderer, act} from '../test-renderer.js';
import {describe, expect, it, jest} from '@jest/globals';
import {ObservabilityConfig} from '../../../src/components/ObservabilityConfig.js';

(globalThis as any).IS_REACT_ACT_ENVIRONMENT = true;

const baseConfig = {
    observability: true,
    langfuseHost: '',
    langfuseHostOverride: false,
    langfusePublicKey: '',
    langfuseSecretKey: '',
    enableLangfusePrompts: true,
    langfusePromptLabel: 'production',
    autoEvaluation: true,
    evaluationModel: 'judge-model',
    minToolCalls: 3,
    minEvidence: 1,
    evalMaxWaitSecs: 30,
    evalPollIntervalSecs: 5,
    evalSummaryMaxChars: 8000,
} as any;

describe('ObservabilityConfig', () => {
    it('toggles Phoenix independently and hides its fields when disabled', () => {
        const onConfigChange = jest.fn();
        let view!: ReactTestRenderer;
        act(() => {
            view = TestRenderer.create(
                <ObservabilityConfig
                    config={{...baseConfig, observability: false, phoenixObservability: false}}
                    onConfigChange={onConfigChange}
                />
            );
        });

        expect(JSON.stringify(view.toJSON())).not.toContain('Phoenix Host');
        act(() => {
            view.root.findAllByType('input').find(input => input.props.id === 'phoenixObservability')!.props.onChange({target: {checked: true}});
        });
        expect(onConfigChange).toHaveBeenCalledWith({phoenixObservability: true});
    });

    it('renders empty Phoenix defaults, validates the host, and emits field edits', () => {
        const onConfigChange = jest.fn();
        let view!: ReactTestRenderer;
        const config = {...baseConfig, observability: false, phoenixObservability: true};
        act(() => {
            view = TestRenderer.create(<ObservabilityConfig config={config} onConfigChange={onConfigChange}/>);
        });

        expect(JSON.stringify(view.toJSON())).toContain('Required when Phoenix is enabled.');
        const fields = [
            ['http://localhost:6006', 'phoenixHost', 'http://trace.local:6006'],
            ['cyber-autoagent', 'phoenixProjectName', 'assessment'],
            ['(none)', 'phoenixApiKey', 'test-api-key'],
        ];
        for (const [placeholder, field, value] of fields) {
            const input = view.root.findAllByType('input').find(input => input.props.placeholder === placeholder)!;
            expect(input.props.value).toBe('');
            act(() => input.props.onChange({target: {value}}));
            expect(onConfigChange).toHaveBeenCalledWith({[field]: value});
        }

        act(() => {
            view.update(
                <ObservabilityConfig
                    config={{...config, phoenixHost: 'http://trace.local:6006',
                        phoenixProjectName: 'assessment', phoenixApiKey: 'test-api-key'}}
                    onConfigChange={onConfigChange}
                />
            );
        });
        expect(JSON.stringify(view.toJSON())).not.toContain('Required when Phoenix is enabled.');
        for (const [placeholder, , value] of fields) {
            expect(view.root.findAllByType('input').find(input => input.props.placeholder === placeholder)!.props.value).toBe(value);
        }
        expect(view.root.findAllByType('input').find(input => input.props.placeholder === '(none)')!.props.type).toBe('password');
        act(() => {
            view.root.findAllByType('input').find(input => input.props.id === 'phoenixObservability')!.props.onChange({target: {checked: false}});
        });
        expect(onConfigChange).toHaveBeenCalledWith({phoenixObservability: false});
    });

    it('renders enabled observability fields and emits config changes', () => {
        const onConfigChange = jest.fn();
        let view!: ReactTestRenderer;
        act(() => {
            view = TestRenderer.create(<ObservabilityConfig config={baseConfig} onConfigChange={onConfigChange}/>);
        });

        const inputs = view.root.findAllByType('input');
        const buttons = view.root.findAllByType('button');
        const select = view.root.findByType('select');

        act(() => {
            inputs.find(input => input.props.id === 'observability')!.props.onChange({target: {checked: false}});
            inputs.find(input => input.props.id === 'langfuseHostOverride')!.props.onChange({target: {checked: true}});
            inputs.find(input => input.props.type === 'password')!.props.onChange({target: {value: 'secret'}});
            inputs[1].props.onChange({target: {value: 'http://trace.local'}});
            inputs[3].props.onChange({target: {value: 'public'}});
            buttons[0].props.onClick();
            buttons[1].props.onClick();
            buttons[2].props.onClick();
            select.props.onChange({target: {value: 'staging'}});
            inputs.find(input => input.props.value === 3)!.props.onChange({target: {value: '7'}});
            inputs.find(input => input.props.value === 1)!.props.onChange({target: {value: '2'}});
            inputs.find(input => input.props.value === 30)!.props.onChange({target: {value: '45'}});
            inputs.find(input => input.props.value === 5)!.props.onChange({target: {value: '9'}});
            inputs.find(input => input.props.value === 8000)!.props.onChange({target: {value: '12000'}});
            inputs.find(input => input.props.id === 'enableLangfusePrompts')!.props.onChange({target: {checked: false}});
            inputs.find(input => input.props.id === 'autoEvaluation')!.props.onChange({target: {checked: false}});
            inputs.find(input => input.props.value === 'judge-model')!.props.onChange({target: {value: 'new-judge'}});
        });

        expect(onConfigChange).toHaveBeenCalledWith({observability: false});
        expect(onConfigChange).toHaveBeenCalledWith({langfuseHostOverride: true});
        expect(onConfigChange).toHaveBeenCalledWith({langfuseSecretKey: 'secret'});
        expect(onConfigChange).toHaveBeenCalledWith({langfuseHost: 'http://trace.local'});
        expect(onConfigChange).toHaveBeenCalledWith({langfusePublicKey: 'public'});
        expect(onConfigChange).toHaveBeenCalledWith({langfuseHost: 'http://localhost:3000', langfuseHostOverride: false});
        expect(onConfigChange).toHaveBeenCalledWith({langfuseHost: 'http://langfuse-web:3000', langfuseHostOverride: true});
        expect(onConfigChange).toHaveBeenCalledWith({langfuseHost: 'https://cloud.langfuse.com', langfuseHostOverride: true});
        expect(onConfigChange).toHaveBeenCalledWith({langfusePromptLabel: 'staging'});
        expect(onConfigChange).toHaveBeenCalledWith({minToolCalls: 7});
        expect(onConfigChange).toHaveBeenCalledWith({minEvidence: 2});
        expect(onConfigChange).toHaveBeenCalledWith({evalMaxWaitSecs: 45});
        expect(onConfigChange).toHaveBeenCalledWith({evalPollIntervalSecs: 9});
        expect(onConfigChange).toHaveBeenCalledWith({evalSummaryMaxChars: 12000});
        expect(onConfigChange).toHaveBeenCalledWith({enableLangfusePrompts: false});
        expect(onConfigChange).toHaveBeenCalledWith({autoEvaluation: false});
        expect(onConfigChange).toHaveBeenCalledWith({evaluationModel: 'new-judge'});
    });

    it('renders disabled status without optional observability panels', () => {
        let view!: ReactTestRenderer;
        act(() => {
            view = TestRenderer.create(
                <ObservabilityConfig
                    config={{...baseConfig, observability: false, autoEvaluation: false}}
                    onConfigChange={jest.fn()}
                />
            );
        });
        const text = JSON.stringify(view.toJSON());

        expect(text).toContain('Observability disabled');
        expect(text).not.toContain('Langfuse Host');
        expect(text).not.toContain('Evaluation Model');
    });

    it('uses fallback values and auto-detected status copy', () => {
        let view!: ReactTestRenderer;
        act(() => {
            view = TestRenderer.create(
                <ObservabilityConfig
                    config={{
                        ...baseConfig,
                        langfuseHost: 'http://configured',
                        langfuseHostOverride: false,
                        langfusePublicKey: 'pk',
                        langfuseSecretKey: 'sk',
                        enableLangfusePrompts: false,
                        langfusePromptLabel: undefined,
                        evaluationModel: '',
                        minToolCalls: undefined,
                        minEvidence: undefined,
                        evalMaxWaitSecs: undefined,
                        evalPollIntervalSecs: undefined,
                        evalSummaryMaxChars: undefined,
                    }}
                    onConfigChange={jest.fn()}
                />
            );
        });

        const inputs = view.root.findAllByType('input');
        expect(inputs.find(input => input.props.value === 3)).toBeDefined();
        expect(inputs.find(input => input.props.value === 1)).toBeDefined();
        expect(inputs.find(input => input.props.value === 30)).toBeDefined();
        expect(inputs.find(input => input.props.value === 5)).toBeDefined();
        expect(inputs.find(input => input.props.value === 8000)).toBeDefined();
        expect(JSON.stringify(view.toJSON())).toContain('auto-detected host');
    });
});
