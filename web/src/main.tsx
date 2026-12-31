import {QueryClientProvider} from '@tanstack/react-query';
import {RouterProvider} from '@tanstack/react-router';
import {LayerProvider} from '@astryxdesign/core/Layer';
import {LinkProvider} from '@astryxdesign/core/Link';
import {Theme} from '@astryxdesign/core/theme';
import {neutralTheme} from '@astryxdesign/theme-neutral/built';
import {StrictMode} from 'react';
import {createRoot} from 'react-dom/client';

import {queryClient} from './api';
import {LoginGate} from './LoginGate';
import {AppLink, router} from './router';
import './styles.css';

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    <QueryClientProvider client={queryClient}>
      <Theme theme={neutralTheme}>
        {/* The buttons for deleting files are on the right, where messages would cover them. */}
        <LayerProvider toast={{position: 'bottomStart'}}>
          <LinkProvider component={AppLink}>
            <LoginGate>
              <RouterProvider router={router} />
            </LoginGate>
          </LinkProvider>
        </LayerProvider>
      </Theme>
    </QueryClientProvider>
  </StrictMode>,
);
