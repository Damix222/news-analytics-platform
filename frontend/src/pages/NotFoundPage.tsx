import { Link } from 'react-router-dom';
import { DOMINO_PATH } from '../components/Layout';

export function NotFoundPage() {
  return (
    <section className="page">
      <div className="state state--empty">
        <h1 className="page__title">Страница не найдена</h1>
        <p className="state__hint">Возможно, ссылка устарела. Вернитесь к списку компаний.</p>
        <Link to={DOMINO_PATH} className="button button--secondary">
          К ленте «Эффекта Домино»
        </Link>
      </div>
    </section>
  );
}
