package com.wp.learn_servlet;

import org.springframework.boot.SpringApplication;
import org.springframework.boot.autoconfigure.SpringBootApplication;

@SpringBootApplication
@ServletComponentScan
public class LearnServletApplication {
	public static void main(String[] args) {
		SpringApplication.run(LearnServletApplication.class, args);
	}

}
