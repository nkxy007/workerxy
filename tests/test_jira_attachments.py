import unittest
from unittest.mock import patch, MagicMock, mock_open
import os

from utils.atlassian.jira_helper import JiraClient

class TestJiraAttachments(unittest.TestCase):
    def setUp(self):
        self.client = JiraClient("https://test.atlassian.net", "user@test.com", "token")
        
    @patch('utils.atlassian.jira_helper.requests.request')
    def test_get_ticket_details_with_attachments(self, mock_request):
        mock_response = MagicMock()
        mock_response.ok = True
        mock_response.status_code = 200
        mock_response.text = '{"key": "PROJ-123"}'
        mock_response.json.return_value = {
            "key": "PROJ-123",
            "fields": {
                "summary": "Test Ticket",
                "attachment": [
                    {
                        "id": "10000",
                        "filename": "test.txt",
                        "size": 1024,
                        "mimeType": "text/plain",
                        "created": "2023-01-01T12:00:00.000+0000"
                    }
                ]
            }
        }
        mock_request.return_value = mock_response
        
        details = self.client.get_ticket_details("PROJ-123")
        self.assertIn("attachments", details)
        self.assertEqual(len(details["attachments"]), 1)
        self.assertEqual(details["attachments"][0]["id"], "10000")
        self.assertEqual(details["attachments"][0]["filename"], "test.txt")

    @patch('utils.atlassian.jira_helper.requests.get')
    def test_download_attachment(self, mock_get):
        mock_meta_response = MagicMock()
        mock_meta_response.ok = True
        mock_meta_response.status_code = 200
        mock_meta_response.text = '{"id": "10000"}'
        mock_meta_response.json.return_value = {
            "id": "10000",
            "filename": "test.png",
            "content": "https://test.atlassian.net/rest/api/3/attachment/content/10000"
        }
        
        mock_content_response = MagicMock()
        mock_content_response.ok = True
        mock_content_response.status_code = 200
        mock_content_response.text = 'binary data'
        mock_content_response.iter_content.return_value = [b"binary data"]
        
        # requests.get is called twice
        mock_get.side_effect = [mock_meta_response, mock_content_response]
        
        with patch('os.makedirs') as mock_makedirs, patch('builtins.open', mock_open()) as mocked_file, patch('os.path.expanduser', return_value="/tmp/attachments"):
            path = self.client.download_attachment("10000", save_dir="/tmp/attachments")
            
            mock_makedirs.assert_called_once_with("/tmp/attachments", exist_ok=True)
            self.assertEqual(path, "/tmp/attachments/test.png")
            mocked_file.assert_called_once_with("/tmp/attachments/test.png", "wb")
            mocked_file().write.assert_called_with(b"binary data")

if __name__ == "__main__":
    unittest.main()
