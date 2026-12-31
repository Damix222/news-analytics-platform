import { ROLE_LABELS } from '../api/dictionaries';
import { useDemoActor } from './DemoActorContext';

/** Shown when /me answers 401: the backend does not know who is asking. */
export function RolePicker() {
  const { setActorId } = useDemoActor();
  return (
    <div className="state role-picker">
      <p className="state__title">Выберите демо-роль</p>
      <p className="state__hint">
        Лента и выводы зависят от роли. Это демонстрационный выбор, а не вход в банк: настоящая авторизация не
        используется.
      </p>
      <div className="role-picker__options">
        <button type="button" className="button button--primary" onClick={() => setActorId('demo_ceo')}>
          {ROLE_LABELS.ceo} (CEO)
        </button>
        <button type="button" className="button button--primary" onClick={() => setActorId('demo_cfo')}>
          {ROLE_LABELS.cfo} (CFO)
        </button>
      </div>
    </div>
  );
}
