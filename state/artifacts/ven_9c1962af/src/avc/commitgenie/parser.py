def parse_commit(message: str) -> str:
    rules = {'feat': 'Added', 'fix': 'Fixed'}
    prefix = message.split(':')[0].lower()
    return rules.get(prefix, 'Changed')

class CommitGenieClient:
    def __init__(self, token=None):
        self.token = token
    def get_changelog(self, provider, repo, pr):
        return f"# Changelog\n## Added\n- Mocked feature for {repo} PR {pr}"