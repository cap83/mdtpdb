package io.mdtpdb.kafka.connect;

import java.util.ArrayList;
import java.util.HashMap;
import java.util.List;
import java.util.Map;
import org.apache.kafka.common.config.ConfigDef;
import org.apache.kafka.connect.connector.Task;
import org.apache.kafka.connect.sink.SinkConnector;

public final class MdtpdbFlightSinkConnector extends SinkConnector {
    private Map<String, String> configProps = new HashMap<>();

    @Override
    public void start(Map<String, String> props) {
        configProps = new HashMap<>(props);
    }

    @Override
    public Class<? extends Task> taskClass() {
        return MdtpdbFlightSinkTask.class;
    }

    @Override
    public List<Map<String, String>> taskConfigs(int maxTasks) {
        List<Map<String, String>> configs = new ArrayList<>();
        for (int i = 0; i < maxTasks; i++) {
            Map<String, String> taskConfig = new HashMap<>(configProps);
            taskConfig.put("task.id", Integer.toString(i));
            configs.add(taskConfig);
        }
        return configs;
    }

    @Override
    public void stop() {
    }

    @Override
    public ConfigDef config() {
        return MdtpdbSinkConfig.configDef();
    }

    @Override
    public String version() {
        return "0.1.0";
    }
}
