import requests

class CommitGenieClient:
    def __init__(self, token=None):
        self.token = token
    
    def get_commits(self, provider, repo, pr):
        if provider == 'github':
            url = f'https://api.github.com/repos/{repo}/pulls/{pr}/commits'
        else:
            url = f'https://gitlab.com/api/v4/projects/{repo.replace("/", "%2F")}/merge_requests/{pr}/commits'
        
        headers = {'Authorization': f'Bearer {self.token}'} if self.token else {}
        resp = requests.get(url, headers=headers)
        resp.raise_for_status()
        return resp.json()
