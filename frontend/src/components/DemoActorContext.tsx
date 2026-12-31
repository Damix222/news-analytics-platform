import { createContext, useCallback, useContext, useState, type ReactNode } from 'react';
import { getDemoActorId, setDemoActorId } from '../demoActor';

interface DemoActorValue {
  actorId: string | null;
  setActorId: (actorId: string | null) => void;
}

const DemoActorContext = createContext<DemoActorValue>({ actorId: null, setActorId: setDemoActorId });

/** Keeps the chosen demo role in React state so screens reload without leaving the page. */
export function DemoActorProvider({ children }: { children: ReactNode }) {
  const [actorId, setState] = useState(getDemoActorId);
  const setActorId = useCallback((next: string | null) => {
    setDemoActorId(next);
    setState(next);
  }, []);
  return <DemoActorContext.Provider value={{ actorId, setActorId }}>{children}</DemoActorContext.Provider>;
}

export const useDemoActor = () => useContext(DemoActorContext);
