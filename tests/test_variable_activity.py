import unittest
from unittest.mock import Mock, patch
from scripts.variable_activity import ArrivalClock, VariableActivity
from scripts.preloaded_chain import SteadyStateCoverage
from scripts.run_simulation import BitcoinTrafficGenerator, CommandRunner


class VariableActivityTests(unittest.TestCase):
    def trace(self, seed):
        clock = ArrivalClock(seed, 10)
        now = 0
        times = []
        for _ in range(100):
            now = clock.next(now)
            times.append(now)
        return times

    def test_reproducible_arrivals_change_with_seed_and_have_variable_gaps(self):
        first = self.trace('seed')
        self.assertEqual(first, self.trace('seed'))
        self.assertNotEqual(first, self.trace('other'))
        gaps = [b-a for a,b in zip([0]+first, first)]
        self.assertTrue(all(gap > 0 for gap in gaps))
        self.assertGreater(max(gaps)/min(gaps), 10)

    def test_independent_senders_no_replay_of_missed_events(self):
        activity = VariableActivity('seed', ['a','b'], {'a': .5, 'b': .5}, 10)
        activity.ready('a', 0); activity.ready('b', 0)
        self.assertNotEqual(activity.due['a'], activity.due['b'])
        self.assertTrue(activity.ready('a', 10000))
        self.assertFalse(activity.ready('a', 10000))
        self.assertGreater(activity.due['a'], 10000)

    def test_full_block_schedule_varies_count_and_keeps_all_thirds(self):
        counts = set()
        for seed in range(20):
            def schedule():
                c = SteadyStateCoverage(Mock(), [Mock()], [{'hash':str(i)} for i in range(50)], str(seed))
                c.activity_profile = 'varied-v1'; c.begin(100,1900)
                return c
            c = schedule(); counts.add(c.expected)
            times = [event[0] for event in c.schedule]
            self.assertEqual(times, [event[0] for event in schedule().schedule])
            self.assertEqual(len({b['hash'] for _,b,_ in c.schedule}),c.expected)
            for third in range(3):
                self.assertTrue(any(100+third*600 <= t < 100+(third+1)*600 for t in times))
        self.assertGreater(len(counts),1)

    def test_varied_runtime_broadcasts_mesh_load_and_blocks_without_legacy_rounds(self):
        traffic = BitcoinTrafficGenerator('test',CommandRunner(),'seed','small',
                                         timing_profile='spaced',activity_profile='varied-v1')
        traffic.delayed_nodes_joined = True
        for node in traffic.active_nodes: node.balance = Mock(return_value=1)
        traffic._transaction_outputs = Mock(return_value={'address': .001})
        traffic._submit_transaction = Mock()
        traffic._generate_load_transaction = Mock()
        traffic._generate_block_safely = Mock()
        traffic._send_mesh_transactions_safely = Mock()
        traffic._disconnect_expired_connections = Mock()
        traffic._record_open_connections_at_capture_end = Mock()
        clock = [0.]
        def sleep(seconds): clock[0] += seconds
        with patch('scripts.run_simulation.time.time',side_effect=lambda: clock[0]), \
             patch('scripts.run_simulation.time.sleep',side_effect=sleep):
            traffic.run_until(600)
        self.assertGreater(traffic._submit_transaction.call_count,10)
        self.assertGreater(traffic._generate_load_transaction.call_count,0)
        self.assertGreater(traffic._generate_block_safely.call_count,0)
        traffic._send_mesh_transactions_safely.assert_not_called()


if __name__ == '__main__': unittest.main()
