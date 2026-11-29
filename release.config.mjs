// Releases are cut from Conventional Commits on main. Each release sets the version in
// pyproject.toml and uv.lock, commits them back, creates a GitHub release, and hands the version to
// the workflow, which then publishes the container image.
export default {
  branches: ['main'],
  tagFormat: 'v${version}',
  plugins: [
    [
      '@semantic-release/commit-analyzer',
      {
        preset: 'conventionalcommits',
        // Downbeet is still 0.x, so breaking changes bump the minor version instead of releasing
        // 1.0.0. Remove this rule when it's ready for 1.0.
        releaseRules: [{ breaking: true, release: 'minor' }],
      },
    ],
    ['@semantic-release/release-notes-generator', { preset: 'conventionalcommits' }],
    [
      '@semantic-release/exec',
      {
        prepareCmd: 'uv version ${nextRelease.version}',
        // The image build runs after semantic-release, in the same job, and needs the version.
        publishCmd: 'echo "version=${nextRelease.version}" >> "$GITHUB_OUTPUT"',
      },
    ],
    [
      '@semantic-release/git',
      {
        assets: ['pyproject.toml', 'uv.lock'],
        message: 'chore(release): ${nextRelease.version} [skip ci]\n\n${nextRelease.notes}',
      },
    ],
    '@semantic-release/github',
  ],
};
