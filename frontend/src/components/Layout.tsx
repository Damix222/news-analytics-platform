import { Link, NavLink, Outlet, useLocation } from 'react-router-dom';
import { config } from '../config';
import { DEMO_ACTOR_IDS } from '../demoActor';
import { DemoActorProvider, useDemoActor } from './DemoActorContext';
import { Icon, type IconName } from './Icon';
import { ModeBanner } from './ModeBanner';
import { ROLE_LABELS } from '../api/dictionaries';

const ACTOR_ROLES: Record<(typeof DEMO_ACTOR_IDS)[number], keyof typeof ROLE_LABELS> = {
  demo_ceo: 'ceo',
  demo_cfo: 'cfo',
};

const ROLE_INITIALS: Record<keyof typeof ROLE_LABELS, string> = { ceo: 'ГД', cfo: 'ФД' };

/** Sections of the bank that only frame the demo: shown for context, not clickable. */
const BANK_SECTIONS: [IconName, string][] = [
  ['requests', 'Заявки'],
  ['plus', 'Новый платёж'],
  ['operations', 'Лента операций'],
  ['clock', 'Платежи в работе'],
  ['import', 'Импорт реестров'],
  ['statement', 'Выписка'],
  ['accounts', 'Счета'],
  ['counterparties', 'Контрагенты'],
  ['certificate', 'Справки'],
  ['invoice', 'Счета на оплату'],
  ['card', 'Карты'],
];

export const DOMINO_PATH = '/domino';

export function Layout() {
  return (
    <DemoActorProvider>
      <Shell />
    </DemoActorProvider>
  );
}

function Shell() {
  const { actorId } = useDemoActor();
  const { pathname } = useLocation();
  // Company screens belong to the Domino section even though their URLs start with /companies.
  const inDomino = pathname === DOMINO_PATH || pathname.startsWith('/companies/');

  return (
    <div className="app">
      <ModeBanner mode={config.mode} />
      <div className="shell">
        <aside className="sidebar">
          <Link to="/" className="brand">
            <span className="brand__mark" aria-hidden="true">
              А
            </span>
            <span className="brand__text">Альфа-Бизнес</span>
            <span className="brand__tag">демо</span>
          </Link>
          {/* The permanent entry point required by the case: always visible, on every screen. */}
          <nav className="sidebar__nav" aria-label="Разделы">
            <ul className="sidebar__list">
              <li>
                <NavLink to="/" end className="sidebar__item">
                  <Icon name="home" />
                  Главная
                </NavLink>
              </li>
              <li>
                <NavLink to={DOMINO_PATH} className={`sidebar__item${inDomino ? ' active' : ''}`}>
                  <Icon name="domino" />
                  Эффект Домино
                  <span className="pill pill--new">новое</span>
                </NavLink>
              </li>
            </ul>
            <p className="sidebar__caption" aria-hidden="true">
              Сервисы Альфа-Бизнеса
              <span>недоступны в демо</span>
            </p>
            <ul className="sidebar__list sidebar__list--bank" aria-label="Разделы банка, недоступные в демо">
              {BANK_SECTIONS.map(([icon, label]) => (
                <li key={label}>
                  <span className="sidebar__item sidebar__item--off" title="Недоступно в демо-версии">
                    <Icon name={icon} />
                    {label}
                  </span>
                </li>
              ))}
            </ul>
          </nav>
        </aside>

        <div className="workspace">
          <header className="topbar">
            <span className="topbar__icons" aria-hidden="true">
              <Icon name="mail" />
              <Icon name="bell" />
            </span>
            <Link to={DOMINO_PATH} className="topbar__companies">
              <span className="avatar-stack" aria-hidden="true">
                <span className="avatar avatar--xs avatar--tone-1" />
                <span className="avatar avatar--xs avatar--tone-2" />
                <span className="avatar avatar--xs avatar--tone-3" />
                <span className="avatar avatar--xs avatar--tone-4" />
              </span>
              <span className="topbar__companies-text">
                Мои компании
                <span className="topbar__caption">доступ демо-роли</span>
              </span>
            </Link>
            <RoleSwitch />
          </header>
          <main className="main">
            {/* Role changes every answer: remount the screen on the same URL (company stays selected). */}
            <Outlet key={actorId ?? 'no-actor'} />
          </main>
          <footer className="footer">
            Демонстрационный прототип команды «Стальные алгоритмы» в стилистике Альфа-Бизнеса. Не является банковским
            кабинетом; демо-роль — не авторизация. Все компании, платежи и новости вымышлены. Материалы не являются инвестиционной рекомендацией.
          </footer>
        </div>
      </div>
    </div>
  );
}

/** Demo role selector styled as the profile pill. A demo choice, not a sign-in. */
function RoleSwitch() {
  const { actorId, setActorId } = useDemoActor();
  const role = actorId && actorId in ACTOR_ROLES ? ACTOR_ROLES[actorId as keyof typeof ACTOR_ROLES] : null;
  return (
    <label className="role-switch">
      <span className="role-switch__avatar" aria-hidden="true">
        {role ? ROLE_INITIALS[role] : '?'}
      </span>
      <span className="role-switch__body">
        <span className="role-switch__caption">Демо-роль</span>
        <select
          className="role-switch__select"
          aria-label="Демо-роль"
          value={actorId ?? ''}
          onChange={(e) => setActorId(e.target.value || null)}
        >
          <option value="">Не выбрана</option>
          {DEMO_ACTOR_IDS.map((id) => (
            <option key={id} value={id}>
              {ROLE_LABELS[ACTOR_ROLES[id]]}
            </option>
          ))}
        </select>
      </span>
      <Icon name="chevronDown" size={16} className="role-switch__chevron" />
    </label>
  );
}

