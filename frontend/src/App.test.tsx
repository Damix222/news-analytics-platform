import { fireEvent, render, screen, within } from '@testing-library/react';
import { RouterProvider, createMemoryRouter } from 'react-router-dom';
import { describe, expect, it, vi } from 'vitest';
import { getDemoActorId, setDemoActorId } from './demoActor';

vi.mock('./config', () => ({
  config: { apiBaseUrl: '', mode: 'fixtures', demoActorId: null },
  readConfig: vi.fn(),
}));

const { routes } = await import('./routes');

function renderAt(path: string) {
  return render(<RouterProvider router={createMemoryRouter(routes, { initialEntries: [path] })} />);
}

describe('app shell', () => {
  it('shows the synthetic-data banner and asks for a role without an actor', async () => {
    setDemoActorId(null);
    renderAt('/');
    expect(screen.getByRole('note')).toHaveTextContent('Синтетические данные');
    expect(await screen.findByText('Выберите демо-роль')).toBeInTheDocument();
  });

  it('lists synthetic companies for a demo actor (large_only=true by default)', async () => {
    setDemoActorId('demo_cfo');
    renderAt('/domino');
    // Shared fixtures have is_large_business=null, so the default filter shows nothing.
    expect(await screen.findByText('Нет доступных компаний')).toBeInTheDocument();
    expect(screen.getByText('Роль: Финансовый директор')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Показать все доступные компании' }));
    expect(await screen.findByText('Синтетическая компания 001')).toBeInTheDocument();
    expect(screen.getByText('Синтетическая компания 002')).toBeInTheDocument();
  });

  it('asks for a role on 401 and loads the screen after the choice', async () => {
    setDemoActorId(null);
    renderAt('/domino');
    fireEvent.click(await screen.findByRole('button', { name: /Финансовый директор/ }));
    expect(await screen.findByText('Роль: Финансовый директор')).toBeInTheDocument();
    expect(getDemoActorId()).toBe('demo_cfo');
  });

  it('routes to the Domino graph', async () => {
    setDemoActorId('demo_ceo');
    renderAt('/companies/U_DEMO_001/graph');
    expect(await screen.findByRole('heading', { name: /^Альфа-Эффект Домино/ })).toBeInTheDocument();
  });

  it('keeps the Alfa-Business entry point and the disclaimer on every screen', async () => {
    setDemoActorId('demo_cfo');
    for (const path of ['/', '/domino', '/companies/U_DEMO_001', '/companies/U_DEMO_001/graph', '/nope']) {
      const { unmount } = renderAt(path);
      const nav = screen.getByRole('navigation', { name: 'Разделы' });
      expect(within(nav).getByRole('link', { name: /Эффект Домино/ })).toHaveAttribute('href', '/domino');
      expect(within(nav).getByRole('link', { name: 'Главная' })).toHaveAttribute('href', '/');
      expect(screen.getByText(/Материалы не являются инвестиционной рекомендацией/)).toBeInTheDocument();
      unmount();
    }
  });

  it('marks the Domino section as current on company screens', () => {
    setDemoActorId('demo_cfo');
    renderAt('/companies/U_DEMO_001/graph');
    const nav = screen.getByRole('navigation', { name: 'Разделы' });
    expect(within(nav).getByRole('link', { name: /Эффект Домино/ })).toHaveClass('active');
    expect(within(nav).getByRole('link', { name: 'Главная' })).not.toHaveClass('active');
  });

  it('shows not found for unknown paths', () => {
    renderAt('/nope');
    expect(screen.getByRole('heading', { name: 'Страница не найдена' })).toBeInTheDocument();
  });
});
