(() => {
  const form = document.querySelector('#auth-form');
  const message = document.querySelector('#message');
  const submitButton = document.querySelector('#submit-button');
  const registerButton = document.querySelector('#register');
  const modePrompt = document.querySelector('#switch-prompt');
  const passwordInput = document.querySelector('#password');
  let mode = 'login';

  const hash = new URLSearchParams(window.location.hash.slice(1));
  const token = hash.get('token');
  const oauthError = hash.get('error');
  if (token) {
    localStorage.setItem('servicepulse_token', token);
    history.replaceState(null, '', location.pathname);
    location.replace('/dashboard.html');
  } else if (localStorage.getItem('servicepulse_token')) {
    location.replace('/dashboard.html');
  }

  const oauthMessages = {
    invalid_or_expired_state: 'That sign-in link expired. Please try again.',
    github_authorization_failed: 'GitHub authorization was cancelled or failed.',
    github_identity_unavailable: 'We couldn’t retrieve a verified GitHub identity. Please try again.',
    account_exists_sign_in_with_password: 'An account with this email already exists. Sign in with your password.',
    account_creation_failed: 'We couldn’t create your account. Please try again.',
    account_unavailable: 'We couldn’t access your account. Please try again.',
  };
  if (oauthError) {
    message.textContent = oauthMessages[oauthError] || 'GitHub sign-in didn’t work. Please try again.';
    history.replaceState(null, '', location.pathname);
  }

  function setMode(nextMode) {
    mode = nextMode;
    const registering = mode === 'register';
    document.querySelector('#form-kicker').textContent = registering ? 'MAKE YOURSELF AT HOME' : 'WELCOME BACK';
    document.querySelector('#form-title').textContent = registering ? 'Start with a clear view.' : 'Good to see you.';
    document.querySelector('#form-description').textContent = registering
      ? 'Create an account and add your first monitor.'
      : 'Sign in to check on your services.';
    submitButton.innerHTML = registering ? 'Create account <span aria-hidden="true">→</span>' : 'Sign in <span aria-hidden="true">→</span>';
    registerButton.textContent = registering ? 'Sign in instead' : 'Create an account';
    modePrompt.textContent = registering ? 'Already have an account?' : 'New to ServicePulse?';
    passwordInput.autocomplete = registering ? 'new-password' : 'current-password';
    passwordInput.setAttribute('aria-describedby', 'message');
    message.textContent = '';
    message.classList.remove('success');
  }

  registerButton.addEventListener('click', () => setMode(mode === 'login' ? 'register' : 'login'));

  form.addEventListener('submit', async (event) => {
    event.preventDefault();
    message.textContent = '';
    message.classList.remove('success');
    submitButton.disabled = true;
    submitButton.innerHTML = mode === 'register' ? 'Creating account…' : 'Signing in…';
    const values = Object.fromEntries(new FormData(form));

    try {
      if (mode === 'register') {
        const registration = await fetch('/api/v1/auth/register', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(values),
        });
        if (!registration.ok) {
          const body = await registration.json();
          throw new Error(body.detail || 'Could not create your account.');
        }
        setMode('login');
        message.textContent = 'Account created. Sign in with your new password.';
        message.classList.add('success');
      }

      const response = await fetch('/api/v1/auth/login', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(values),
      });
      const data = await response.json();
      if (!response.ok) {
        if (response.status === 429) {
          const minutes = Math.max(1, Math.ceil(Number(response.headers.get('Retry-After') || 60) / 60));
          throw new Error(`Too many login attempts. Try again in ${minutes} minute${minutes === 1 ? '' : 's'}.`);
        }
        throw new Error(data.detail || 'Sign in failed. Please try again.');
      }
      localStorage.setItem('servicepulse_token', data.access_token);
      location.replace('/dashboard.html');
    } catch (error) {
      message.textContent = error.message;
      message.classList.remove('success');
    } finally {
      submitButton.disabled = false;
      submitButton.innerHTML = mode === 'register' ? 'Create account <span aria-hidden="true">→</span>' : 'Sign in <span aria-hidden="true">→</span>';
    }
  });
})();
