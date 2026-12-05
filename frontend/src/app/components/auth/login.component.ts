// src/app/components/auth/login.component.ts
import { Component, signal } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { AuthService } from '../../services/auth.service';
import { errorMessage } from '../../utils/error-message';

@Component({
  selector: 'app-login',
  standalone: true,
  imports: [FormsModule],
  template: `
    <div class="min-h-dvh bg-gray-950 flex items-center justify-center p-4">
      <div class="w-full max-w-sm">

        <div class="flex items-center justify-center gap-3 mb-6">
          <div class="w-10 h-10 rounded-xl bg-gradient-to-br from-blue-600 to-sky-500
                      flex items-center justify-center text-xl shadow-lg shadow-blue-500/20 shrink-0"
               aria-hidden="true">🩺</div>
          <div class="leading-tight">
            <p class="text-base font-bold text-white tracking-tight">Agentic Medical Assistant</p>
            <p class="text-xs text-gray-600">Report analysis &amp; risk flagging</p>
          </div>
        </div>

        @if (auth.mustChangePassword()) {
          <form (ngSubmit)="submitChange()" class="bg-gray-900 border border-gray-800 rounded-2xl p-6
                                                   shadow-lg shadow-black/30" autocomplete="off">
            <h1 class="text-lg font-semibold text-white mb-1">Choose a new password</h1>
            <p class="text-xs text-gray-500 mb-5">
              You signed in with a temporary password. Set your own to continue (at least 10 characters).
            </p>

            <label for="cp-current"
                   class="block text-xs font-semibold text-gray-400 uppercase tracking-wider mb-2">
              Temporary password
            </label>
            <input id="cp-current" name="current" type="password" [(ngModel)]="currentPassword"
                   autocomplete="current-password" required
                   class="w-full bg-gray-950 border border-gray-700 rounded-lg px-4 py-2.5 mb-4
                          text-gray-200 text-sm focus:outline-none focus:border-blue-500
                          focus:ring-1 focus:ring-blue-500 transition-colors" />

            <label for="cp-new"
                   class="block text-xs font-semibold text-gray-400 uppercase tracking-wider mb-2">
              New password
            </label>
            <input id="cp-new" name="new" type="password" [(ngModel)]="newPassword"
                   autocomplete="new-password" required minlength="10"
                   class="w-full bg-gray-950 border border-gray-700 rounded-lg px-4 py-2.5 mb-4
                          text-gray-200 text-sm focus:outline-none focus:border-blue-500
                          focus:ring-1 focus:ring-blue-500 transition-colors" />

            <label for="cp-confirm"
                   class="block text-xs font-semibold text-gray-400 uppercase tracking-wider mb-2">
              Confirm new password
            </label>
            <input id="cp-confirm" name="confirm" type="password" [(ngModel)]="confirmPassword"
                   autocomplete="new-password" required
                   class="w-full bg-gray-950 border border-gray-700 rounded-lg px-4 py-2.5 mb-4
                          text-gray-200 text-sm focus:outline-none focus:border-blue-500
                          focus:ring-1 focus:ring-blue-500 transition-colors" />

            @if (error()) {
              <div role="alert"
                   class="mb-4 rounded-lg p-3 border border-red-500/40 bg-red-500/10 text-sm text-red-300">
                {{ error() }}
              </div>
            }

            <button type="submit" [disabled]="!canChange() || loading()"
                    class="w-full py-2.5 rounded-lg font-semibold text-sm tracking-wide transition-all
                           bg-gradient-to-r from-blue-600 to-sky-500 text-white
                           hover:shadow-lg hover:shadow-blue-500/25
                           disabled:opacity-40 disabled:cursor-not-allowed">
              {{ loading() ? 'Saving...' : 'Set password and continue' }}
            </button>
            <button type="button" (click)="cancelChange()"
                    class="w-full mt-4 text-xs text-gray-500 hover:text-gray-300 underline
                           underline-offset-2 transition-colors">
              Sign out
            </button>
          </form>
        } @else {
        <div class="bg-gray-900 border border-gray-800 rounded-2xl p-6 shadow-lg shadow-black/30">
          <div role="tablist" aria-label="Sign in as" class="grid grid-cols-2 gap-1 p-1 mb-5 rounded-lg bg-gray-950 border border-gray-800">
            <button type="button" role="tab" [attr.aria-selected]="mode() === 'clinician'" (click)="setMode('clinician')"
                    [class]="tabClass('clinician')">Clinician</button>
            <button type="button" role="tab" [attr.aria-selected]="mode() === 'patient'" (click)="setMode('patient')"
                    [class]="tabClass('patient')">Patient</button>
          </div>

          @if (mode() === 'clinician') {
          <form (ngSubmit)="submit()" autocomplete="on">
            <h1 class="text-lg font-semibold text-white mb-1">Clinician sign in</h1>
            <p class="text-xs text-gray-500 mb-5">Use your username and password.</p>

            <label for="login-username" class="block text-xs font-semibold text-gray-400 uppercase tracking-wider mb-2">Username</label>
            <input id="login-username" name="username" type="text" [(ngModel)]="username"
                   autocomplete="username" required autocapitalize="none" spellcheck="false" class="w-full bg-gray-950 border border-gray-700 rounded-lg px-4 py-2.5 mb-4 text-gray-200 text-sm focus:outline-none focus:border-blue-500 focus:ring-1 focus:ring-blue-500 transition-colors" />

            <label for="login-password" class="block text-xs font-semibold text-gray-400 uppercase tracking-wider mb-2">Password</label>
            <input id="login-password" name="password" type="password" [(ngModel)]="password"
                   autocomplete="current-password" required class="w-full bg-gray-950 border border-gray-700 rounded-lg px-4 py-2.5 mb-4 text-gray-200 text-sm focus:outline-none focus:border-blue-500 focus:ring-1 focus:ring-blue-500 transition-colors" />

            @if (error()) {
            <div role="alert"
                 class="mb-4 rounded-lg p-3 border border-red-500/40 bg-red-500/10 text-sm text-red-300">
              {{ error() }}
            </div>
          }

            <button type="submit" [disabled]="!username || !password || loading()" class="w-full py-2.5 rounded-lg font-semibold text-sm tracking-wide transition-all bg-gradient-to-r from-blue-600 to-sky-500 text-white hover:shadow-lg hover:shadow-blue-500/25 disabled:opacity-40 disabled:cursor-not-allowed">
              {{ loading() ? 'Signing in...' : 'Sign in' }}
            </button>
          </form>
          } @else {
          <form (ngSubmit)="submitPatient()" autocomplete="on">
            <h1 class="text-lg font-semibold text-white mb-1">Patient sign in</h1>
            <p class="text-xs text-gray-500 mb-5">Enter your name and the patient ID on your report. No password needed.</p>

            <label for="patient-name" class="block text-xs font-semibold text-gray-400 uppercase tracking-wider mb-2">Your name</label>
            <input id="patient-name" name="patientName" type="text" [(ngModel)]="patientName"
                   autocomplete="name" required maxlength="100" class="w-full bg-gray-950 border border-gray-700 rounded-lg px-4 py-2.5 mb-4 text-gray-200 text-sm focus:outline-none focus:border-blue-500 focus:ring-1 focus:ring-blue-500 transition-colors" />

            <label for="patient-id" class="block text-xs font-semibold text-gray-400 uppercase tracking-wider mb-2">Patient ID</label>
            <input id="patient-id" name="patientId" type="text" [(ngModel)]="patientId"
                   autocomplete="off" required maxlength="64" autocapitalize="none" spellcheck="false" class="w-full bg-gray-950 border border-gray-700 rounded-lg px-4 py-2.5 mb-4 text-gray-200 text-sm focus:outline-none focus:border-blue-500 focus:ring-1 focus:ring-blue-500 transition-colors" />

            @if (error()) {
            <div role="alert"
                 class="mb-4 rounded-lg p-3 border border-red-500/40 bg-red-500/10 text-sm text-red-300">
              {{ error() }}
            </div>
          }

            <button type="submit" [disabled]="patientName.trim().length < 2 || !patientId.trim() || loading()" class="w-full py-2.5 rounded-lg font-semibold text-sm tracking-wide transition-all bg-gradient-to-r from-blue-600 to-sky-500 text-white hover:shadow-lg hover:shadow-blue-500/25 disabled:opacity-40 disabled:cursor-not-allowed">
              {{ loading() ? 'Signing in...' : 'View my reports' }}
            </button>
          </form>
          }
        </div>
        }
      </div>
    </div>
  `,
})
export class LoginComponent {
  mode = signal<'clinician' | 'patient'>('clinician');
  username = '';
  password = '';
  patientName = '';
  patientId = '';
  currentPassword = '';
  newPassword = '';
  confirmPassword = '';
  loading = signal(false);
  error = signal<string | null>(null);

  constructor(public auth: AuthService) {}

  canChange(): boolean {
    return !!this.currentPassword && this.newPassword.length >= 10 && this.newPassword === this.confirmPassword;
  }

  submitChange(): void {
    if (!this.canChange() || this.loading()) return;
    if (this.newPassword === this.currentPassword) {
      this.error.set('Choose a password different from the temporary one.');
      return;
    }
    this.loading.set(true);
    this.error.set(null);
    this.auth.changePassword(this.currentPassword, this.newPassword).subscribe({
      next: () => {
        this.loading.set(false);
        this.currentPassword = this.newPassword = this.confirmPassword = '';
      },
      error: (err) => {
        this.loading.set(false);
        this.error.set(errorMessage(err, 'Could not change the password. Try again.'));
      },
    });
  }

  cancelChange(): void {
    this.currentPassword = this.newPassword = this.confirmPassword = '';
    this.error.set(null);
    this.auth.logout();
  }

  setMode(m: 'clinician' | 'patient'): void {
    this.mode.set(m);
    this.error.set(null);
    this.password = '';
  }

  tabClass(m: 'clinician' | 'patient'): string {
    const base = 'py-2 rounded-md text-sm font-semibold transition-colors ';
    return base + (this.mode() === m ? 'bg-blue-600 text-white' : 'text-gray-400 hover:text-gray-200');
  }

  submitPatient(): void {
    const name = this.patientName.trim();
    const id = this.patientId.trim();
    if (name.length < 2 || !id || this.loading()) return;
    this.loading.set(true);
    this.error.set(null);
    this.auth.patientLogin(name, id).subscribe({
      next: () => this.loading.set(false),
      error: (err) => {
        this.loading.set(false);
        this.error.set(errorMessage(err, 'Sign-in failed. Check your name and patient ID and try again.'));
      },
    });
  }

  submit(): void {
    if (!this.username || !this.password || this.loading()) return;
    this.loading.set(true);
    this.error.set(null);
    this.auth.login(this.username.trim(), this.password).subscribe({
      next: () => {
        this.loading.set(false);
        this.password = '';
      },
      error: (err) => {
        this.loading.set(false);
        this.password = '';
        this.error.set(
          errorMessage(err, 'Sign-in failed. Check your username and password and try again.')
        );
      },
    });
  }
}
