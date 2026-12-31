import {useQuery} from '@tanstack/react-query';
import {Button} from '@astryxdesign/core/Button';
import {Card} from '@astryxdesign/core/Card';
import {Icon} from '@astryxdesign/core/Icon';
import {Text} from '@astryxdesign/core/Text';
import {TextInput} from '@astryxdesign/core/TextInput';
import {VStack} from '@astryxdesign/core/VStack';
import {LogIn} from 'lucide-react';
import {useEffect, useState, type ReactNode} from 'react';

import {loginQuery, queryClient, request} from './api';
import {errorMessage, LoadError} from './components';

/** Shows the login page instead of the app until the user is logged in. */
export function LoginGate({children}: {children: ReactNode}) {
  const {data, error, refetch} = useQuery(loginQuery);
  if (data?.is_logged_in) {
    return children;
  }
  if (data) {
    return <LoginPage isPasswordSet={data.is_required} />;
  }
  return error ? <LoadError title="Could not load filemanager" error={error} onRetry={() => void refetch()} /> : null;
}

function LoginPage({isPasswordSet}: {isPasswordSet: boolean}) {
  const [password, setPassword] = useState('');
  const [error, setError] = useState<string>();
  const [isRunning, setIsRunning] = useState(false);

  // Nothing of what was loaded before should stay in memory after logging out.
  useEffect(() => queryClient.removeQueries({predicate: ({queryKey}) => queryKey[0] !== loginQuery.queryKey[0]}), []);

  async function submit() {
    if (isRunning) {
      return;
    }
    setError(undefined);
    setIsRunning(true);
    try {
      await request('POST', '/session', {password});
      const {is_logged_in} = await queryClient.fetchQuery({...loginQuery, staleTime: 0});
      if (!is_logged_in) {
        setError('The browser did not keep the login. Open this page with https:// and allow cookies for it.');
      }
    } catch (caught) {
      setError(errorMessage(caught));
    } finally {
      setIsRunning(false);
    }
  }

  return (
    <main className="login">
      <Card padding={6} width={360}>
        <VStack gap={4}>
          <Text type="large" weight="bold">
            filemanager
          </Text>
          {isPasswordSet ? (
            <>
              <TextInput
                label="Password"
                type="password"
                autoComplete="current-password"
                hasAutoFocus
                value={password}
                onChange={setPassword}
                onEnter={() => void submit()}
              />
              {error && (
                <span className="wrap" role="alert" style={{color: 'var(--color-text-error)'}}>
                  {error}
                </span>
              )}
              <Button
                label="Log in"
                variant="primary"
                icon={<Icon icon={LogIn} size="sm" />}
                isLoading={isRunning}
                onClick={() => void submit()}
              />
            </>
          ) : (
            <Text>Set a password on the server first, with: filemanager --set-password. Then reload this page.</Text>
          )}
        </VStack>
      </Card>
    </main>
  );
}
