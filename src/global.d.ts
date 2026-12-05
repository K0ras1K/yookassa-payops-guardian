import type { connect, HarnesslyError } from './app-sdk';

declare global {
  interface Window {
    /** The app SDK, put there by <script src="/__hl/app-sdk.js"> in index.html. */
    harnessly: { connect: typeof connect; HarnesslyError: typeof HarnesslyError };
  }
}

export {};
