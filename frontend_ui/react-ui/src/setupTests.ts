// jest-dom adds custom jest matchers for asserting on DOM nodes.
// allows you to do things like:
// expect(element).toHaveTextContent(/react/i)
// learn more: https://github.com/testing-library/jest-dom
import '@testing-library/jest-dom';

// CRA's Jest 27 resolver predates React Router's package subpath exports.
jest.mock('react-router-dom', () => {
  (globalThis as any).TextEncoder = require('util').TextEncoder;
  return jest.requireActual('react-router');
});
