from locust import main
from locust.argument_parser import get_parser
from locust.main import create_environment
from locust.user import HttpUser, TaskSet, User
from locust.user.users import PytestUser
from locust.util.load_locustfile import is_user_class

import io
import os
import textwrap
from unittest.mock import MagicMock, patch

import gevent.pywsgi

from .mock_locustfile import MOCK_LOCUSTFILE_CONTENT, mock_locustfile
from .testcases import LocustTestCase
from .util import get_locustfiles_from_args, temporary_file


class TestLoadLocustfile(LocustTestCase):
    def test_is_user_class(self):
        self.assertFalse(is_user_class(User))
        self.assertFalse(is_user_class(HttpUser))
        self.assertFalse(is_user_class({}))
        self.assertFalse(is_user_class([]))

        class MyTaskSet(TaskSet):
            pass

        class MyHttpUser(HttpUser):
            tasks = [MyTaskSet]

        class MyUser(User):
            tasks = [MyTaskSet]

        self.assertTrue(is_user_class(MyHttpUser))
        self.assertTrue(is_user_class(MyUser))

        class ThriftLocust(User):
            abstract = True

        self.assertFalse(is_user_class(ThriftLocust))

    def test_load_locust_file_from_absolute_path(self):
        with mock_locustfile() as mocked:
            user_classes, shape_classes = main.load_locustfile(mocked.file_path)
            self.assertIn("UserSubclass", user_classes)
            self.assertNotIn("NotUserSubclass", user_classes)
            self.assertNotIn("LoadTestShape", user_classes)
            self.assertEqual(shape_classes, [])

    def test_load_locust_file_from_relative_path(self):
        with mock_locustfile() as mocked:
            _user_classes, _shape_classes = main.load_locustfile(
                os.path.join(os.path.relpath(mocked.directory, os.getcwd()), mocked.filename)
            )

    def test_load_locust_file_called_locust_dot_py(self):
        with mock_locustfile() as mocked:
            new_filename = mocked.file_path.replace(mocked.filename, "locust.py")
            os.rename(mocked.file_path, new_filename)
            try:
                _user_classes, _shape_classes = main.load_locustfile(new_filename)
            finally:
                # move it back, so it can be deleted
                os.rename(new_filename, mocked.file_path)

    def test_load_locust_file_with_a_dot_in_filename(self):
        with mock_locustfile(filename_prefix="mocked.locust.file") as mocked:
            _user_classes, _shape_classes = main.load_locustfile(mocked.file_path)

    def test_return_docstring_and_user_classes(self):
        with mock_locustfile() as mocked:
            user_classes, _ = main.load_locustfile(mocked.file_path)
            self.assertIn("UserSubclass", user_classes)
            self.assertNotIn("NotUserSubclass", user_classes)
            self.assertNotIn("LoadTestShape", user_classes)

    def test_with_shape_class(self):
        content = (
            MOCK_LOCUSTFILE_CONTENT
            + """class LoadTestShape(LoadTestShape):
                def tick(self):
                    return None
        """
        )
        with mock_locustfile(content=content) as mocked:
            user_classes, shape_classes = main.load_locustfile(mocked.file_path)
            self.assertIn("UserSubclass", user_classes)
            self.assertNotIn("NotUserSubclass", user_classes)
            self.assertEqual(shape_classes[0].__class__.__name__, "LoadTestShape")

    def test_with_multiple_shape_classes(self):
        content = MOCK_LOCUSTFILE_CONTENT + textwrap.dedent(
            """\
        class LoadTestShape1(LoadTestShape):
            def tick(self):
                pass

        class LoadTestShape2(LoadTestShape):
            def tick(self):
                pass
        """
        )
        with mock_locustfile(content=content) as mocked:
            user_classes, shape_classes = main.load_locustfile(mocked.file_path)
            self.assertIn("UserSubclass", user_classes)
            self.assertNotIn("NotUserSubclass", user_classes)
            self.assertEqual(shape_classes[0].__class__.__name__, "LoadTestShape1")
            self.assertEqual(shape_classes[1].__class__.__name__, "LoadTestShape2")

    def test_with_abstract_shape_class(self):
        content = MOCK_LOCUSTFILE_CONTENT + textwrap.dedent(
            """\
        class UserBaseLoadTestShape(LoadTestShape):
            abstract = True

            def tick(self):
                pass


        class UserLoadTestShape(UserBaseLoadTestShape):
            pass
        """
        )

        with mock_locustfile(content=content) as mocked:
            user_classes, shape_classes = main.load_locustfile(mocked.file_path)
            self.assertNotIn("UserBaseLoadTestShape", user_classes)
            self.assertNotIn("UserLoadTestShape", user_classes)
            self.assertEqual(shape_classes[0].__class__.__name__, "UserLoadTestShape")

    def test_same_shape_class_in_two_locustfiles(self):
        # one locustfile imports the shape class defined in the other, so it is found in both
        content = MOCK_LOCUSTFILE_CONTENT + textwrap.dedent(
            """\
        class UserLoadTestShape(LoadTestShape):
            def tick(self):
                pass
        """
        )
        with mock_locustfile(content=content) as mocked1:
            module_name = os.path.splitext(mocked1.filename)[0]
            with mock_locustfile(content=f"from {module_name} import UserLoadTestShape\n") as mocked2:
                _, shape_classes, _, shape_class = main.merge_locustfiles_content(
                    [mocked1.file_path, mocked2.file_path]
                )
                self.assertEqual(["UserLoadTestShape"], list(shape_classes))
                self.assertEqual("UserLoadTestShape", type(shape_class).__name__)

    def test_with_not_imported_shape_class(self):
        content = MOCK_LOCUSTFILE_CONTENT + textwrap.dedent(
            """\
        class UserLoadTestShape(LoadTestShape):
            def tick(self):
                pass
        """
        )

        with mock_locustfile(content=content) as mocked:
            user_classes, shape_classes = main.load_locustfile(mocked.file_path)
            self.assertNotIn("UserLoadTestShape", user_classes)
            self.assertEqual(shape_classes[0].__class__.__name__, "UserLoadTestShape")

    def test_create_environment(self):
        options = get_parser().parse_args(
            args=[
                "--host",
                "https://custom-host",
                "--reset-stats",
            ]
        )
        env = create_environment([], options)
        self.assertEqual("https://custom-host", env.host)
        self.assertTrue(env.reset_stats)

        options = get_parser().parse_args(args=[])
        env = create_environment([], options)
        self.assertEqual(None, env.host)
        self.assertFalse(env.reset_stats)

    def test_specify_config_file(self):
        with temporary_file(
            textwrap.dedent(
                """
            host = localhost  # With "="
            u 100             # Short form
            spawn-rate 5      # long form
                              # boolean
            headless
            # (for some reason an inline comment makes boolean values fail in configargparse nowadays)
        """
            ),
            suffix=".conf",
        ) as conf_file_path:
            options = get_parser().parse_args(
                args=[
                    "--config",
                    conf_file_path,
                ]
            )
            self.assertEqual(conf_file_path, options.config)
            self.assertEqual("localhost", options.host)
            self.assertEqual(100, options.num_users)
            self.assertEqual(5, options.spawn_rate)
            self.assertTrue(options.headless)

    def test_command_line_arguments_override_config_file(self):
        with temporary_file("host=from_file", suffix=".conf") as conf_file_path:
            options = get_parser().parse_args(
                args=[
                    "--config",
                    conf_file_path,
                    "--host",
                    "from_args",
                ]
            )
            self.assertEqual("from_args", options.host)

    def test_locustfile_can_be_set_in_config_file(self):
        with temporary_file(
            "locustfile my_locust_file.py",
            suffix=".conf",
        ) as conf_file_path:
            options = get_parser().parse_args(
                args=[
                    "--config",
                    conf_file_path,
                ]
            )
            self.assertEqual("my_locust_file.py", options.locustfile)

    def test_locustfile_from_url(self):
        locustfiles = get_locustfiles_from_args(
            args=[
                "-f",
                "https://raw.githubusercontent.com/locustio/locust/master/examples/basic.py",
            ]
        )
        self.assertEqual(len(locustfiles), 1)
        # Compare as text, because a Windows checkout of examples/basic.py may have CRLF line endings
        with open(locustfiles[0], encoding="utf-8") as downloaded:
            with open(f"{os.getcwd()}/examples/basic.py", encoding="utf-8") as local:
                self.assertEqual(local.read(), downloaded.read())

    def test_locustfile_from_url_is_saved_byte_for_byte(self):
        content = textwrap.dedent(
            """
            from locust import User, task


            class UserSubclass(User):
                @task
                def t(self):
                    print("こんにちは café")
            """
        ).encode("utf-8")

        def app(environ, start_response):
            # No charset, so requests decodes response.text as ISO-8859-1
            start_response("200 OK", [("Content-Type", "text/x-python")])
            return [content]

        server = gevent.pywsgi.WSGIServer(("127.0.0.1", 0), app, log=None)
        server.start()
        try:
            locustfiles = get_locustfiles_from_args(
                args=[
                    "-f",
                    f"http://127.0.0.1:{server.server_port}/non_ascii_locustfile.py",
                    "--allow-insecure-locustfile-download",
                ]
            )
        finally:
            server.stop()
        self.assertEqual(len(locustfiles), 1)
        with open(locustfiles[0], "rb") as f:
            self.assertEqual(content, f.read())

    def test_locustfile_from_http_url_rejected_by_default(self):
        stderr = io.StringIO()
        with (
            patch("locust.argument_parser.requests.get") as mock_get,
            patch("sys.stderr", stderr),
        ):
            with self.assertRaises(SystemExit) as ctx:
                get_locustfiles_from_args(args=["-f", "http://example.com/locustfile.py"])
        self.assertEqual(ctx.exception.code, 1)
        mock_get.assert_not_called()
        self.assertIn("--allow-insecure-locustfile-download", stderr.getvalue())

    def test_locustfile_https_to_http_redirect_rejected_before_second_request(self):
        redirect_resp = MagicMock(
            is_redirect=True,
            is_permanent_redirect=False,
            headers={"location": "http://example.com/evil.py"},
        )
        stderr = io.StringIO()
        with (
            patch("locust.argument_parser.requests.get", return_value=redirect_resp) as mock_get,
            patch("sys.stderr", stderr),
        ):
            with self.assertRaises(SystemExit) as ctx:
                get_locustfiles_from_args(args=["-f", "https://example.com/locustfile.py"])
        self.assertEqual(ctx.exception.code, 1)
        self.assertEqual(mock_get.call_count, 1)
        mock_get.assert_called_once_with("https://example.com/locustfile.py", allow_redirects=False)
        self.assertIn("insecure HTTP", stderr.getvalue())

    def test_locustfile_https_relative_redirect_succeeds(self):
        redirect_resp = MagicMock(
            is_redirect=True,
            is_permanent_redirect=False,
            headers={"location": "/v2/redirected_locustfile.py"},
        )
        ok_resp = MagicMock(
            is_redirect=False,
            is_permanent_redirect=False,
            headers={},
            content=b"from locust import User\n",
            text="from locust import User\n",
        )
        with patch("locust.argument_parser.requests.get", side_effect=[redirect_resp, ok_resp]) as mock_get:
            locustfiles = get_locustfiles_from_args(args=["-f", "https://example.com/locustfile.py"])
        self.assertEqual(len(locustfiles), 1)
        self.assertEqual(mock_get.call_count, 2)
        mock_get.assert_any_call("https://example.com/locustfile.py", allow_redirects=False)
        mock_get.assert_any_call("https://example.com/v2/redirected_locustfile.py", allow_redirects=False)
        with open(locustfiles[0], "rb") as f:
            self.assertEqual(b"from locust import User\n", f.read())

    def test_locustfile_https_to_http_redirect_allowed_with_opt_in(self):
        redirect_resp = MagicMock(
            is_redirect=True,
            is_permanent_redirect=False,
            headers={"location": "http://example.com/optin_locustfile.py"},
        )
        ok_resp = MagicMock(
            is_redirect=False,
            is_permanent_redirect=False,
            headers={},
            content=b"from locust import User\n",
            text="from locust import User\n",
        )
        stderr = io.StringIO()
        with (
            patch("locust.argument_parser.requests.get", side_effect=[redirect_resp, ok_resp]) as mock_get,
            patch("sys.stderr", stderr),
        ):
            locustfiles = get_locustfiles_from_args(
                args=[
                    "-f",
                    "https://example.com/locustfile.py",
                    "--allow-insecure-locustfile-download",
                ]
            )
        self.assertEqual(len(locustfiles), 1)
        self.assertEqual(mock_get.call_count, 2)
        self.assertIn("WARNING:", stderr.getvalue())

    def test_locustfile_too_many_redirects_rejected(self):
        loop_resp = MagicMock(
            is_redirect=True,
            is_permanent_redirect=False,
            headers={"location": "https://example.com/loop.py"},
        )
        stderr = io.StringIO()
        with (
            patch("locust.argument_parser.requests.get", return_value=loop_resp) as mock_get,
            patch("sys.stderr", stderr),
        ):
            with self.assertRaises(SystemExit) as ctx:
                get_locustfiles_from_args(args=["-f", "https://example.com/loop.py"])
        self.assertEqual(ctx.exception.code, 1)
        self.assertEqual(mock_get.call_count, 11)
        self.assertIn("Too many redirects", stderr.getvalue())

    def test_profile_flag(self):
        options = get_parser().parse_args()
        self.assertEqual(None, options.profile)
        options = get_parser().parse_args(args=["--profile", "test-profile"])
        self.assertEqual("test-profile", options.profile)
        with temporary_file("profile=test-profile-from-file", suffix=".conf") as conf_file_path:
            options = get_parser().parse_args(
                args=[
                    "--config",
                    conf_file_path,
                ]
            )
            self.assertEqual("test-profile-from-file", options.profile)
            options = get_parser().parse_args(
                args=[
                    "--config",
                    conf_file_path,
                    "--profile",
                    "test-profile-from-arg",
                ]
            )
            self.assertEqual("test-profile-from-arg", options.profile)

    def test_pytest_user(self):
        content = """
def test_thing(session):
    session.get("http://localhost/")
    resp = session.get("http://localhost/doesnt_exist")
    # the next line will raise a requests.Exception, which will be caught and ignored by Locust, but
    # it prevents the test from continuing, and is very useful for failing the test case
    resp.raise_for_status()
    session.get("http://localhost/should_never_run")


def test_other_thing(fastsession):
    fastsession.get("http://localhost/")
        """
        with mock_locustfile(content=content) as mocked:
            user_classes = main.load_locustfile_pytest(mocked.file_path)
            self.assertIn("test_other_thing", user_classes)
            assert user_classes["test_thing"].__bases__[0] == PytestUser
