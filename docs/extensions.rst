.. _extensions:

======================
Third party extensions
======================

Support for load testing other protocols, reporting etc
-------------------------------------------------------

-  `locust-plugins <https://github.com/SvenskaSpel/locust-plugins/>`__

   -  request logging & graphing
   -  new protocols like selenium/webdriver, http users that
      load html page resources
   -  readers (ways to get test data into your tests)
   -  wait time (custom wait time functions)
   -  checks (adds command line parameters to set locust exit code based
      on requests/s, error percentage and average response times)

Automatically translate a browser recording (HAR-file) to a locustfile
----------------------------------------------------------------------

-  `har2locust <https://github.com/SvenskaSpel/har2locust>`__

Workers written in other languages than Python
----------------------------------------------

A Locust master and a Locust worker communicate by exchanging
`msgpack <http://msgpack.org/>`__ messages, which is supported by many
languages. So, you can write your User tasks in any languages you like.
For convenience, some libraries do the job as a worker runner. They run
your User tasks, and report to master regularly.

-  `Boomer <https://github.com/myzhan/boomer/>`__ - Go
-  `Locust4j <https://github.com/myzhan/locust4j>`__ - Java

MaxoPerf load-testing plugins
-----------------------------

-  `maxoperf-locust-llm <https://github.com/MaxoPerf/load-testing-plugins/tree/main/locust/llm>`__ -
   load testing of streaming LLM APIs (OpenAI-compatible and Anthropic) with time to first token
-  `maxoperf-locust-grpc <https://github.com/MaxoPerf/load-testing-plugins/tree/main/locust/grpc>`__ -
   a ``GrpcUser`` for unary and streaming gRPC calls, with TLS and mTLS
-  `maxoperf-locust-live-control <https://github.com/MaxoPerf/load-testing-plugins/tree/main/locust/live-control>`__ -
   change the number of users, pause and change properties of a running test
