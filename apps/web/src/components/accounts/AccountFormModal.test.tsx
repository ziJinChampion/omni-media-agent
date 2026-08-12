import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';
import AccountFormModal from './AccountFormModal';

function renderForm() {
  const onSubmit = vi.fn();
  render(<AccountFormModal open onSubmit={onSubmit} onCancel={vi.fn()} />);
  return onSubmit;
}

async function fillRequiredFields() {
  await userEvent.type(screen.getByLabelText('账号名称'), 'deep-sea');
  await userEvent.type(screen.getByLabelText('关键词'), '深海生物');
}

describe('AccountFormModal', () => {
  it('submits Chinese as the default post language', async () => {
    const onSubmit = renderForm();

    await fillRequiredFields();
    await userEvent.click(screen.getByRole('button', { name: '创建账号' }));

    expect(onSubmit).toHaveBeenCalledWith(expect.objectContaining({ language: 'zh' }));
  });

  it('submits the language the operator picked', async () => {
    const onSubmit = renderForm();

    await fillRequiredFields();
    await userEvent.selectOptions(screen.getByLabelText('推文语言'), 'ja');
    await userEvent.click(screen.getByRole('button', { name: '创建账号' }));

    expect(onSubmit).toHaveBeenCalledWith(expect.objectContaining({ language: 'ja' }));
  });
});
