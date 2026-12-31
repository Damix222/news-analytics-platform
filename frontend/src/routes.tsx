import { Suspense, lazy } from 'react';
import type { RouteObject } from 'react-router-dom';
import { DOMINO_PATH, Layout } from './components/Layout';
import { DominoHomePage } from './pages/DominoHomePage';
import { HomePage } from './pages/HomePage';
import { LoadingState } from './components/States';
import { NewsDetailPage } from './pages/NewsDetailPage';
import { NewsFeedPage } from './pages/NewsFeedPage';
import { NotFoundPage } from './pages/NotFoundPage';

// React Flow is the largest dependency: load it only when the graph is opened.
const DominoPage = lazy(() => import('./pages/DominoPage').then((m) => ({ default: m.DominoPage })));

export const routes: RouteObject[] = [
  {
    element: <Layout />,
    children: [
      { index: true, element: <HomePage /> },
      { path: DOMINO_PATH, element: <DominoHomePage /> },
      { path: 'companies/:companyId', element: <NewsFeedPage /> },
      { path: 'companies/:companyId/news/:newsId', element: <NewsDetailPage /> },
      {
        path: 'companies/:companyId/graph',
        element: (
          <Suspense fallback={<LoadingState label="Загружаем финансовый граф…" />}>
            <DominoPage />
          </Suspense>
        ),
      },
      { path: '*', element: <NotFoundPage /> },
    ],
  },
];
