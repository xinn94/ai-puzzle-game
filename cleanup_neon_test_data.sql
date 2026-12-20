DO $$
DECLARE
    feedback_count BIGINT;
    leaderboard_count BIGINT;
    feedback_deleted BIGINT;
    leaderboard_deleted BIGINT;
    feedback_remaining BIGINT;
    leaderboard_remaining BIGINT;
BEGIN
    SELECT COUNT(*)
    INTO feedback_count
    FROM feedback_entries
    WHERE submission_id = '0123456789abcdef0123456789abcdef';

    SELECT COUNT(*)
    INTO leaderboard_count
    FROM leaderboard_scores
    WHERE record_id IN (
        '9a54f37ec89d44ef8ca62057a6815434',
        '2137b3c3bf7a46289992a615208dc8de',
        '5963aa506f444326a6be892418258bcb',
        'e9db17fe5c7c48ca8542327a8b4e9381'
    );

    IF feedback_count <> 1 OR leaderboard_count <> 4 THEN
        RAISE EXCEPTION
            'Precondition failed: expected 1 feedback row and 4 leaderboard rows; found % and %.',
            feedback_count,
            leaderboard_count;
    END IF;

    DELETE FROM feedback_entries
    WHERE submission_id = '0123456789abcdef0123456789abcdef';

    GET DIAGNOSTICS feedback_deleted = ROW_COUNT;
    IF feedback_deleted <> 1 THEN
        RAISE EXCEPTION
            'Expected to delete 1 feedback row; deleted %.',
            feedback_deleted;
    END IF;

    DELETE FROM leaderboard_scores
    WHERE record_id IN (
        '9a54f37ec89d44ef8ca62057a6815434',
        '2137b3c3bf7a46289992a615208dc8de',
        '5963aa506f444326a6be892418258bcb',
        'e9db17fe5c7c48ca8542327a8b4e9381'
    );

    GET DIAGNOSTICS leaderboard_deleted = ROW_COUNT;
    IF leaderboard_deleted <> 4 THEN
        RAISE EXCEPTION
            'Expected to delete 4 leaderboard rows; deleted %.',
            leaderboard_deleted;
    END IF;

    SELECT COUNT(*)
    INTO feedback_remaining
    FROM feedback_entries
    WHERE submission_id = '0123456789abcdef0123456789abcdef';

    SELECT COUNT(*)
    INTO leaderboard_remaining
    FROM leaderboard_scores
    WHERE record_id IN (
        '9a54f37ec89d44ef8ca62057a6815434',
        '2137b3c3bf7a46289992a615208dc8de',
        '5963aa506f444326a6be892418258bcb',
        'e9db17fe5c7c48ca8542327a8b4e9381'
    );

    IF feedback_remaining <> 0 OR leaderboard_remaining <> 0 THEN
        RAISE EXCEPTION
            'Post-delete verification failed: % feedback rows and % leaderboard rows remain.',
            feedback_remaining,
            leaderboard_remaining;
    END IF;
END
$$;
