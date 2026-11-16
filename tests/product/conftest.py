"""Explicit opt-in provider qualification, never a default network inference."""
import os


def pytest_addoption(parser):
    parser.addoption('--litellm-test-executable', '--HARNESS_LITELLM_TEST_EXECUTABLE',
        dest='litellm_test_executable', default=os.environ.get('HARNESS_LITELLM_TEST_EXECUTABLE'),
        help='Explicit path to an independently installed, pinned LiteLLM proxy')
    parser.addoption('--litellm-test-report', dest='litellm_test_report',
        default=os.environ.get('HARNESS_LITELLM_TEST_REPORT'),
        help='Optional destination for the non-secret qualification JSON')
